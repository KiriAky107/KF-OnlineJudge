"""Actual Rust HTTP + PostgreSQL state tests, using explicitly synthetic reports.

No program is compiled/run by this host suite. Root stop proofs and lease-loss
execution are separately required in the independent VM (F05/F06).
"""

import asyncio
import json
import secrets
import socket
import subprocess
from contextlib import asynccontextmanager
from itertools import cycle
from pathlib import Path
from uuid import UUID, uuid4

import asyncpg
import httpx
import pytest
from conftest import ready_consumer
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from test_problems import import_fixture, platform_role
from test_worker_registration import registry_admin

from kf_oj.api.app import create_app
from kf_oj.contracts.submissions import CreateSubmission
from kf_oj.core.settings import Settings
from kf_oj.modules.submissions.public import NodeAdministrator, NodeConflict, judge_group_available

ROOT = Path(__file__).resolve().parents[2]


async def wait_for_coordinator(client: httpx.AsyncClient) -> None:
    for _ in range(100):
        try:
            if (await client.get("/health/ready")).status_code == 200:
                return
        except httpx.TransportError:
            pass
        await asyncio.sleep(0.05)
    raise AssertionError("actual Coordinator not ready")


@asynccontextmanager
async def fixture(
    postgres_url,
    tmp_path,
    monkeypatch,
    *,
    import_builder=import_fixture,
    node_policy=None,
    measurement_epochs=None,
    trace_attempts=False,
    recovery_seconds=1,
):
    _, policy = import_builder(tmp_path / "import")
    engine = create_async_engine(postgres_url)
    platform_role(engine)
    monkeypatch.setattr("kf_oj.api.app.build_engine", lambda _: engine)
    app = create_app(
        Settings(
            _env_file=None,
            environment="test",
            database_url=postgres_url,
            artifact_root=tmp_path / "artifacts",
            judge_admission=policy,
        ),
        judge_ready=ready_consumer,
    )
    url = make_url(postgres_url)
    c = await asyncpg.connect(
        url.set(drivername="postgresql").render_as_string(hide_password=False)
    )
    role = "jp_coord_" + uuid4().hex
    password = secrets.token_hex(32)
    await c.execute(f"CREATE ROLE {role} LOGIN PASSWORD '{password}'")
    await c.execute(f"GRANT kf_oj_coordinator TO {role}")
    coord_url = url.set(drivername="postgresql", username=role, password=password).render_as_string(
        hide_password=False
    )
    # Only loopback control-plane service is started; finite actual systemd scope.
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        port = reserved.getsockname()[1]
    workers = [dict(id=str(uuid4()), token=secrets.token_hex(32)) for _ in range(2)]
    if measurement_epochs is not None:
        for worker, epoch in zip(workers, measurement_epochs, strict=True):
            worker["measurement_epoch"] = epoch
    platform = secrets.token_hex(32)
    config = tmp_path / "coordinator.json"
    config.write_text(
        json.dumps(
            dict(
                listen=f"127.0.0.1:{port}",
                database_url=coord_url,
                workers=workers,
                platform_token=platform,
                admission=(node_policy or policy).model_dump(mode="json"),
                lease_seconds=5,
                recovery_seconds=recovery_seconds,
            )
        )
    )
    config.chmod(0o600)
    unit = "kf-jp-coord-" + uuid4().hex
    binary = ROOT / "judge/target/debug/kf-coordinator"
    assert binary.is_file(), "build actual Coordinator before this acceptance"
    trace_options = (
        [
            "--setenv=RUST_LOG=kf_coordinator::attempt=debug",
            f"--property=StandardError=append:{tmp_path / 'attempt-trace.jsonl'}",
        ]
        if trace_attempts
        else []
    )
    subprocess.run(
        [
            "systemd-run",
            "--user",
            f"--unit={unit}",
            "--collect",
            "--service-type=exec",
            "--property=MemoryMax=128M",
            "--property=MemorySwapMax=0",
            "--property=CPUQuota=50%",
            "--property=TasksMax=32",
            "--property=RuntimeMaxSec=180",
            "--property=NoNewPrivileges=yes",
            *trace_options,
            str(binary),
            "--config",
            str(config),
        ],
        check=True,
        capture_output=True,
    )
    try:
        async with app.router.lifespan_context(app):
            owner = await app.state.identity.create_account(
                "coordinator_fixture", secrets.token_urlsafe(24)
            )
            version = await app.state.problems.import_directory(tmp_path / "import")
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=10) as client:
                await wait_for_coordinator(client)
                props = subprocess.check_output(
                    [
                        "systemctl",
                        "--user",
                        "show",
                        unit,
                        "--property=ControlGroup,MemoryMax,MemorySwapMax,TasksMax,CPUQuotaPerSecUSec,RuntimeMaxUSec,MainPID",
                    ],
                    text=True,
                )
                values = dict(line.split("=", 1) for line in props.splitlines())
                group = Path("/sys/fs/cgroup") / values["ControlGroup"].lstrip("/")
                assert {
                    n: (group / n).read_text().strip()
                    for n in ["memory.max", "memory.swap.max", "pids.max", "cpu.max"]
                } == {
                    "memory.max": "134217728",
                    "memory.swap.max": "0",
                    "pids.max": "32",
                    "cpu.max": "50000 100000",
                }

                async def create(language="c17"):
                    return await app.state.submissions.create(
                        owner,
                        CreateSubmission(
                            problem_version_id=version,
                            language=language,
                            idempotency_key=uuid4(),
                            source="synthetic report fixture; never compiled on host",
                        ),
                    )

                client.fixture_app = app
                client.fixture_account = owner
                client.fixture_version = version
                client.coordinator_unit = unit
                client.coordinator_role = role
                client.coordinator_config = config
                yield client, c, workers, platform, create
    finally:
        subprocess.run(["systemctl", "--user", "stop", unit], check=True, capture_output=True)
        assert (
            subprocess.run(
                ["systemctl", "--user", "is-active", unit], capture_output=True
            ).returncode
            != 0
        )
        if c.is_closed():
            c = await asyncpg.connect(url.set(drivername="postgresql").render_as_string())
        try:
            await c.execute(f"DROP ROLE {role}")
        finally:
            await c.close()


def notice(eid):
    return dict(schema_version=1, kind="judge.evaluation", evaluation_id=str(eid))


def worker_headers(worker, grant=None):
    headers = {"Authorization": "Bearer " + worker["token"]}
    if "node_id" in worker:
        headers["X-Judge-Node-ID"] = worker["node_id"]
    if grant:
        headers["X-Lease-Token"] = grant["lease_token"]
    return headers


async def claim(client, created, worker):
    r = await client.post(
        "/internal/claim", json=notice(created.evaluation_id), headers=worker_headers(worker)
    )
    assert r.status_code == 200, r.text
    return r.json()


async def manifest(c, g):
    v = await c.fetchval(
        "SELECT manifest FROM judge_attempts WHERE id=$1", UUID(g["binding"]["attempt_id"])
    )
    return json.loads(v)


async def stages(client, worker, g):
    h = worker_headers(worker, g)
    for seq, stage, index in [(1, "compiling", None), (2, "running", 0), (3, "running", 1)]:
        r = await client.post(
            "/internal/stage",
            headers=h,
            json=dict(
                schema_version=1,
                kind="judge.stage",
                binding=g["binding"],
                sequence=seq,
                stage=stage,
                case_index=index,
            ),
        )
        assert r.status_code == 204, r.text


def synthetic_report(g, m, verdict="accepted"):
    cases = [
        dict(case_id=c["case_id"], verdict=verdict, cpu_time_us=100, memory_peak_bytes=4096)
        for c in m["cases"]
    ]
    return dict(
        schema_version=1,
        kind="judge.result",
        binding=g["binding"],
        manifest_digest=g["manifest_digest"],
        compilation=dict(
            status="succeeded",
            program=dict(digest="d" * 64, bytes=4096),
            diagnostics="",
            diagnostics_truncated=False,
            cpu_time_us=1000,
            memory_peak_bytes=16384,
        ),
        cases=cases,
        verdict=verdict,
        cleanup_complete=True,
        failure_code=None,
        run_cpu_time_us=len(cases) * 100,
        run_memory_peak_bytes=4096,
    )


def test_actual_attempt_trace_records_commits_once(postgres_url, tmp_path, monkeypatch):
    async def run():
        async with fixture(postgres_url, tmp_path, monkeypatch, trace_attempts=True) as (
            client,
            connection,
            workers,
            _,
            create,
        ):
            created = await create()
            worker = workers[0]
            grant = await claim(client, created, worker)
            headers = worker_headers(worker, grant)
            await stages(client, worker, grant)
            stage = dict(
                schema_version=1,
                kind="judge.stage",
                binding=grant["binding"],
                sequence=3,
                stage="running",
                case_index=1,
            )
            assert (
                await client.post("/internal/stage", headers=headers, json=stage)
            ).status_code == 204
            assert (
                await client.post(
                    "/internal/stage", headers=headers, json=stage | {"case_index": 0}
                )
            ).status_code == 409

            report = synthetic_report(grant, await manifest(connection, grant))
            report["compilation"]["diagnostics"] = "fixture diagnostics remain in the report"
            for _ in range(2):
                response = await client.post("/internal/report", headers=headers, json=report)
                assert response.status_code == 204, response.text

            trace = (tmp_path / "attempt-trace.jsonl").read_text()
            entries = [json.loads(line) for line in trace.splitlines() if line.startswith("{")]
            fields = [
                entry["fields"] for entry in entries if entry["target"] == "kf_coordinator::attempt"
            ]
            assert [(e["operation"], e["state"], e["sequence"]) for e in fields] == [
                ("claim", "claimed", 0),
                ("stage", "compiling", 1),
                ("stage", "running", 2),
                ("stage", "running", 3),
                ("report", "finished", 3),
            ]
            assert [e.get("case_index") for e in fields] == [None, None, 0, 1, 1]
            assert fields[-1]["cleanup_complete"] is True
            for entry in fields:
                assert all(entry[key] == value for key, value in grant["binding"].items())
            assert grant["lease_token"] not in trace
            assert worker["token"] not in trace
            assert report["compilation"]["diagnostics"] not in trace

    asyncio.run(run())


def test_oi_score_uses_best_confirmed_result_per_problem(postgres_url, tmp_path, monkeypatch):
    def scored_package(path, *, slug="fixture-problem", points=(40, 60)):
        package, policy = import_fixture(path, slug=slug)
        (path / "problem.json").write_text(json.dumps(package | {"oi_case_points": list(points)}))
        return package, policy

    async def run():
        async with fixture(postgres_url, tmp_path, monkeypatch, import_builder=scored_package) as (
            client,
            connection,
            workers,
            _,
            create,
        ):
            app = client.fixture_app
            # This scoring fixture submits seven jobs as one owner, independently of rate limits.
            monkeypatch.setattr(app.state.submissions, "redis", None)
            owner = client.fixture_account
            queries = app.state.submission_queries
            assert (await queries.activity(owner)).oi_score is None

            async def complete(created, accepted_cases):
                worker = workers[0]
                grant = await claim(client, created, worker)
                await stages(client, worker, grant)
                report = synthetic_report(grant, await manifest(connection, grant), "wrong_answer")
                for index in accepted_cases:
                    report["cases"][index]["verdict"] = "accepted"
                if len(accepted_cases) == len(report["cases"]):
                    report["verdict"] = "accepted"
                response = await client.post(
                    "/internal/report", json=report, headers=worker_headers(worker, grant)
                )
                assert response.status_code == 204, response.text

            async def submit(actor, version):
                return await app.state.submissions.create(
                    actor,
                    CreateSubmission(
                        problem_version_id=version,
                        language="c17",
                        idempotency_key=uuid4(),
                        source="OI score fixture only; never executed",
                    ),
                )

            pending = await create()
            assert (await queries.activity(owner)).oi_score is None
            await complete(pending, [])
            assert (await queries.activity(owner)).oi_score == 0
            await complete(await create(), [0])
            best = await create()
            await complete(best, [1])
            await connection.execute(
                "UPDATE submissions SET created_at=clock_timestamp()-interval '400 days' "
                "WHERE id=$1",
                best.submission_id,
            )
            scored_package(tmp_path / "revised", points=(35, 65))
            revised = await app.state.problems.import_directory(tmp_path / "revised")
            await complete(await submit(owner, revised), [0])
            assert (await queries.activity(owner)).oi_score == 60

            scored_package(tmp_path / "second", slug="second-oi", points=(25, 75))
            second = await app.state.problems.import_directory(tmp_path / "second")
            await complete(await submit(owner, second), [])
            assert (await queries.activity(owner)).oi_score == 60
            await complete(await submit(owner, second), [0])

            import_fixture(tmp_path / "ordinary", slug="ordinary")
            ordinary = await app.state.problems.import_directory(tmp_path / "ordinary")
            await complete(await submit(owner, ordinary), [0, 1])
            other = await app.state.identity.create_account("oi_other", secrets.token_urlsafe(24))
            await complete(await submit(other, second), [0, 1])
            assert (await queries.activity(owner)).oi_score == 85
            assert (await queries.activity(other)).oi_score == 100

    asyncio.run(run())


def test_actual_auth_claim_competition_stage_fence_and_report(postgres_url, tmp_path, monkeypatch):
    async def run():
        async with fixture(postgres_url, tmp_path, monkeypatch) as (
            client,
            c,
            workers,
            platform,
            create,
        ):
            created = await create()
            n = notice(created.evaluation_id)
            assert (await client.post("/internal/claim", json=n)).status_code == 401
            assert (
                await client.post(
                    "/internal/claim", json=n, headers={"Authorization": "Bearer " + platform}
                )
            ).status_code == 409
            r = await client.post(
                "/internal/claim",
                content=b"x" * 262145,
                headers=worker_headers(workers[0]) | {"Content-Type": "application/json"},
            )
            assert r.status_code == 413
            outcomes = await asyncio.gather(
                *(
                    client.post("/internal/claim", json=n, headers=worker_headers(w))
                    for w in workers
                )
            )
            assert sorted(r.status_code for r in outcomes) == [200, 204]
            g = next(r.json() for r in outcomes if r.status_code == 200)
            w = next(w for w in workers if w["id"] == g["binding"]["worker_id"])
            other = next(w2 for w2 in workers if w2 != w)
            assert await c.fetchval("SELECT count(*) FROM judge_attempts") == 1
            assert (
                await client.post(
                    "/internal/renew", json=g["binding"], headers=worker_headers(other, g)
                )
            ).status_code == 409
            assert (
                await client.post(
                    "/internal/renew",
                    json=g["binding"] | {"fencing_version": 2},
                    headers=worker_headers(w, g),
                )
            ).status_code == 409
            bad = dict(
                schema_version=1,
                kind="judge.stage",
                binding=g["binding"],
                sequence=1,
                stage="running",
                case_index=0,
            )
            assert (
                await client.post("/internal/stage", json=bad, headers=worker_headers(w, g))
            ).status_code == 409
            await stages(client, w, g)
            progress = await client.post(
                "/internal/progress", json=g["binding"], headers=worker_headers(w, g)
            )
            assert progress.status_code == 200
            assert progress.json() == {
                "state": "running",
                "sequence": 3,
                "stage": "running",
                "case_index": 1,
            }
            subprocess.run(
                ["systemctl", "--user", "restart", client.coordinator_unit],
                check=True,
                capture_output=True,
            )
            await wait_for_coordinator(client)
            progress = await client.post(
                "/internal/progress", json=g["binding"], headers=worker_headers(w, g)
            )
            assert progress.status_code == 200 and progress.json()["sequence"] == 3

            assert (
                await client.post("/internal/stage", json=bad, headers=worker_headers(w, g))
            ).status_code == 409
            assert (
                await client.post(
                    "/internal/renew", json=g["binding"], headers=worker_headers(w, g)
                )
            ).status_code == 200
            m = await manifest(c, g)
            report = synthetic_report(g, m)
            wrong = report | {"cases": list(reversed(report["cases"]))}
            assert (
                await client.post("/internal/report", json=wrong, headers=worker_headers(w, g))
            ).status_code == 422
            assert await c.fetchval("SELECT count(*) FROM case_results") == 0
            good = await client.post("/internal/report", json=report, headers=worker_headers(w, g))
            assert good.status_code == 204, good.text
            assert (
                await client.post("/internal/report", json=report, headers=worker_headers(w, g))
            ).status_code == 204
            assert (
                await client.post(
                    "/internal/report",
                    json=synthetic_report(g, m, "wrong_answer"),
                    headers=worker_headers(w, g),
                )
            ).status_code == 409
            assert (
                await c.fetchval("SELECT state FROM evaluations WHERE id=$1", created.evaluation_id)
                == "finished"
            )
            assert await c.fetchval("SELECT count(*) FROM case_results") == 2
            assert (
                await client.post("/internal/claim", json=n, headers=worker_headers(w))
            ).status_code == 204

            queued = await create()
            await c.execute(
                "UPDATE outbox SET delivered_at=clock_timestamp()-interval '31 seconds' "
                "WHERE evaluation_id=$1",
                queued.evaluation_id,
            )
            for _ in range(60):
                if await c.fetchval(
                    "SELECT delivered_at IS NULL FROM outbox WHERE evaluation_id=$1",
                    queued.evaluation_id,
                ):
                    break
                await asyncio.sleep(0.05)
            else:
                raise AssertionError("missing notification not compensated")
            assert (
                await c.fetchval("SELECT state FROM evaluations WHERE id=$1", queued.evaluation_id)
                == "queued"
            )
            await claim(client, queued, w)
            await c.execute(f"ALTER ROLE {client.coordinator_role} NOLOGIN")
            assert (await client.get("/health/ready")).status_code == 503
            assert (await client.get("/health/live")).status_code == 200
            await c.execute(f"ALTER ROLE {client.coordinator_role} LOGIN")

    asyncio.run(run())


def test_actual_report_transaction_rollback(postgres_url, tmp_path, monkeypatch):
    async def run():
        async with fixture(postgres_url, tmp_path, monkeypatch) as (client, c, workers, _, create):
            created = await create()
            w = workers[0]
            g = await claim(client, created, w)
            await stages(client, w, g)
            m = await manifest(c, g)
            await c.execute("""CREATE FUNCTION test_case_reject() RETURNS trigger
                LANGUAGE plpgsql AS $$
                BEGIN IF NEW.position=1 THEN
                    RAISE EXCEPTION 'synthetic rollback';
                END IF; RETURN NEW; END $$""")
            await c.execute(
                "CREATE TRIGGER test_case_reject BEFORE INSERT ON case_results "
                "FOR EACH ROW EXECUTE FUNCTION test_case_reject()"
            )
            r = await client.post(
                "/internal/report", json=synthetic_report(g, m), headers=worker_headers(w, g)
            )
            assert r.status_code == 503, r.text
            assert await c.fetchval("SELECT count(*) FROM case_results") == 0
            assert await c.fetchval("SELECT report FROM judge_attempts") is None
            assert await c.fetchval("SELECT state FROM evaluations") == "running"
            await c.execute("DROP TRIGGER test_case_reject ON case_results")
            await c.execute("DROP FUNCTION test_case_reject()")
            assert (
                await client.post(
                    "/internal/report", json=synthetic_report(g, m), headers=worker_headers(w, g)
                )
            ).status_code == 204

    asyncio.run(run())


def test_renewal_waits_for_brief_database_contention(postgres_url, tmp_path, monkeypatch):
    async def run():
        async with fixture(postgres_url, tmp_path, monkeypatch, recovery_seconds=60) as (
            client,
            connection,
            workers,
            _,
            create,
        ):
            grant = await claim(client, await create(), workers[0])
            pending = await create()

            async def renew():
                return await client.post(
                    "/internal/renew",
                    json=grant["binding"],
                    headers=worker_headers(workers[0], grant),
                )

            async def wait_for_all_database_slots():
                async with asyncio.timeout(2):
                    while True:
                        await connection.execute("SELECT pg_stat_clear_snapshot()")
                        blocked = await connection.fetchval(
                            """SELECT count(*) FROM pg_stat_activity
                               WHERE usename=$1 AND wait_event_type='Lock'
                                 AND query='SELECT pg_advisory_xact_lock(1262907471,0)'""",
                            client.coordinator_role,
                        )
                        if blocked == 4:
                            return
                        await asyncio.sleep(0.01)

            for brief in (True, False):
                async with asyncio.TaskGroup() as requests:
                    async with connection.transaction():
                        await connection.execute("SELECT pg_advisory_xact_lock(1262907471,0)")
                        for _ in range(4):
                            requests.create_task(
                                client.post(
                                    "/internal/claim",
                                    json=notice(pending.evaluation_id),
                                    headers=worker_headers(workers[1]),
                                )
                            )
                        await wait_for_all_database_slots()
                        renewal = requests.create_task(renew())
                        if brief:
                            await asyncio.wait({renewal}, timeout=0.05)
                        else:
                            response = await asyncio.wait_for(renewal, timeout=1)
                            assert response.status_code == 429, response.text
                if brief:
                    response = renewal.result()
                    assert response.status_code == 200, response.text
                    assert response.json()["expires_at_unix_ms"] > grant["expires_at_unix_ms"]

    asyncio.run(run())


def test_actual_expiry_stopping_quarantine_retry_and_old_attempt(
    postgres_url, tmp_path, monkeypatch
):
    async def run():
        async with fixture(postgres_url, tmp_path, monkeypatch) as (client, c, workers, _, create):
            created = await create()
            other = await create()
            w = workers[0]
            g = await claim(client, created, w)
            recovery_write = "UPDATE judge_attempts SET revoked_at=coalesce%"
            competing_claim = "SELECT *,not_before<=clock_timestamp() due FROM evaluations%"

            async def wait_for_blocked_queries(*patterns):
                async with asyncio.timeout(4):
                    while True:
                        await c.execute("SELECT pg_stat_clear_snapshot()")
                        blocked = await c.fetchval(
                            """SELECT count(*) FROM pg_stat_activity
                               WHERE datname=current_database() AND wait_event_type='Lock'
                                 AND query LIKE ANY($1::text[])""",
                            patterns,
                        )
                        if blocked == len(patterns):
                            return
                        await asyncio.sleep(0.01)

            # Lock the attempt after making its deadline imminent. Recovery can lock the
            # evaluation but cannot revoke the attempt until this transaction releases it.
            attempt_id = UUID(g["binding"]["attempt_id"])
            await c.execute(
                "UPDATE judge_attempts SET expires_at=clock_timestamp()+interval '1 second' "
                "WHERE id=$1",
                attempt_id,
            )
            async with asyncio.TaskGroup() as requests:
                async with c.transaction():
                    await c.execute(
                        "SELECT id FROM judge_attempts WHERE id=$1 FOR UPDATE", attempt_id
                    )
                    await wait_for_blocked_queries(recovery_write)
                    late = requests.create_task(
                        client.post(
                            "/internal/claim",
                            json=notice(created.evaluation_id),
                            headers=worker_headers(workers[1]),
                        )
                    )
                    await wait_for_blocked_queries(recovery_write, competing_claim)
            assert late.result().status_code == 204
            assert (
                await c.fetchval(
                    "SELECT count(*) FROM judge_attempts WHERE evaluation_id=$1",
                    created.evaluation_id,
                )
                == 1
            )
            assert (
                await client.post(
                    "/internal/renew", json=g["binding"], headers=worker_headers(w, g)
                )
            ).status_code == 409
            pending = (
                await client.get("/internal/pending-stops", headers=worker_headers(w))
            ).json()
            assert pending == [dict(binding=g["binding"], case_count=2)]
            stopped = dict(
                schema_version=1, kind="judge.stopped", binding=g["binding"], cleanup_complete=False
            )
            assert (
                await client.post("/internal/stopped", json=stopped, headers=worker_headers(w))
            ).status_code == 204
            assert (
                await c.fetchval(
                    "SELECT failure_code FROM evaluations WHERE id=$1", created.evaluation_id
                )
                == "cleanup_failed"
            )
            assert (
                await client.post(
                    "/internal/claim", json=notice(other.evaluation_id), headers=worker_headers(w)
                )
            ).status_code == 429
            stopped["cleanup_complete"] = True
            # Synthetic stop assertion only tests DB state. Actual Root proof is required in VM.
            assert (
                await client.post("/internal/stopped", json=stopped, headers=worker_headers(w))
            ).status_code == 204
            assert (
                await client.post("/internal/stopped", json=stopped, headers=worker_headers(w))
            ).status_code == 204
            assert (
                await c.fetchval("SELECT state FROM evaluations WHERE id=$1", created.evaluation_id)
                == "queued"
            )
            await c.execute(
                "UPDATE evaluations SET not_before=clock_timestamp() WHERE id=$1",
                created.evaluation_id,
            )
            fresh = await claim(client, created, w)
            assert fresh["attempt_number"] == 2 and fresh["binding"]["fencing_version"] == 2
            assert (
                await client.post(
                    "/internal/stage",
                    json=dict(
                        schema_version=1,
                        kind="judge.stage",
                        binding=g["binding"],
                        sequence=1,
                        stage="compiling",
                        case_index=None,
                    ),
                    headers=worker_headers(w, g),
                )
            ).status_code == 409
            assert (
                await client.post("/internal/stopped", json=stopped, headers=worker_headers(w))
            ).status_code == 409

    asyncio.run(run())


def test_concurrent_cancel_and_report_keep_only_the_first_terminal_outcome(
    postgres_url, tmp_path, monkeypatch
):
    async def run():
        async with fixture(postgres_url, tmp_path, monkeypatch) as (
            client,
            connection,
            workers,
            platform,
            create,
        ):
            worker = workers[0]

            async def wait_for_writers(expected):
                async with asyncio.timeout(2):
                    while True:
                        await connection.execute("SELECT pg_stat_clear_snapshot()")
                        count = await connection.fetchval("""
                            SELECT count(*) FROM pg_stat_activity
                            WHERE datname = current_database() AND wait_event_type = 'Lock'
                              AND (query LIKE 'SELECT state,current_attempt_id FROM evaluations%'
                                OR query LIKE 'SELECT e.*,a.worker_id,%FOR UPDATE OF e,a')
                        """)
                        if count == expected:
                            return
                        await asyncio.sleep(0.01)

            for winner in ("cancel", "report"):
                created = await create()
                evaluation = created.evaluation_id
                grant = await claim(client, created, worker)
                await stages(client, worker, grant)
                report = synthetic_report(grant, await manifest(connection, grant))
                requests = {
                    "cancel": {
                        "json": notice(evaluation),
                        "headers": {"Authorization": "Bearer " + platform},
                    },
                    "report": {"json": report, "headers": worker_headers(worker, grant)},
                }
                order = (winner, next(action for action in requests if action != winner))
                async with asyncio.TaskGroup() as group:
                    async with connection.transaction():
                        await connection.execute(
                            "SELECT id FROM evaluations WHERE id=$1 FOR UPDATE", evaluation
                        )
                        calls = {}
                        for position, action in enumerate(order, 1):
                            calls[action] = group.create_task(
                                client.post(f"/internal/{action}", **requests[action])
                            )
                            await wait_for_writers(position)

                assert calls["cancel"].result().status_code == 204
                if winner == "cancel":
                    assert calls["report"].result().status_code == 409
                    stopped = await client.post(
                        "/internal/stopped",
                        json={
                            "schema_version": 1,
                            "kind": "judge.stopped",
                            "binding": grant["binding"],
                            "cleanup_complete": True,
                        },
                        headers=worker_headers(worker),
                    )
                    assert stopped.status_code == 204
                    expected = ("cancelled", "cancelled", False, 0)
                else:
                    assert calls["report"].result().status_code == 204
                    expected = ("finished", "accepted", True, len(report["cases"]))

                assert (
                    await client.post("/internal/report", **requests["report"])
                ).status_code == calls["report"].result().status_code
                state = await connection.fetchrow(
                    """SELECT e.state, e.verdict, e.final_report_digest IS NOT NULL,
                       (SELECT count(*) FROM case_results WHERE evaluation_id=e.id)
                       FROM evaluations e WHERE e.id=$1""",
                    evaluation,
                )
                assert tuple(state) == expected
                assert (
                    await connection.fetchval(
                        "SELECT count(*) FROM judge_attempts WHERE evaluation_id=$1", evaluation
                    )
                    == 1
                )

    asyncio.run(run())


def test_actual_user_cancel_all_stages_and_bounded_infrastructure_retry(
    postgres_url, tmp_path, monkeypatch
):
    async def run():
        async with fixture(postgres_url, tmp_path, monkeypatch) as (
            client,
            c,
            workers,
            platform,
            create,
        ):
            w = workers[0]
            for stage in ["queued", "compiling", "running"]:
                created = await create()
                g = None
                if stage != "queued":
                    g = await claim(client, created, w)
                    r = dict(
                        schema_version=1,
                        kind="judge.stage",
                        binding=g["binding"],
                        sequence=1,
                        stage="compiling",
                        case_index=None,
                    )
                    assert (
                        await client.post("/internal/stage", json=r, headers=worker_headers(w, g))
                    ).status_code == 204
                    if stage == "running":
                        r |= dict(sequence=2, stage="running", case_index=0)
                        assert (
                            await client.post(
                                "/internal/stage", json=r, headers=worker_headers(w, g)
                            )
                        ).status_code == 204
                assert (
                    await client.post(
                        "/internal/cancel",
                        json=notice(created.evaluation_id),
                        headers={"Authorization": "Bearer " + platform},
                    )
                ).status_code == 204
                if g:
                    assert (
                        await c.fetchval(
                            "SELECT state FROM evaluations WHERE id=$1", created.evaluation_id
                        )
                        == "cancelling"
                    )
                    assert (
                        await client.post(
                            "/internal/renew", json=g["binding"], headers=worker_headers(w, g)
                        )
                    ).status_code == 409
                    r = dict(
                        schema_version=1,
                        kind="judge.stopped",
                        binding=g["binding"],
                        cleanup_complete=True,
                    )
                    assert (
                        await client.post("/internal/stopped", json=r, headers=worker_headers(w))
                    ).status_code == 204
                assert (
                    await c.fetchval(
                        "SELECT state FROM evaluations WHERE id=$1", created.evaluation_id
                    )
                    == "cancelled"
                )
            created = await create()
            for number in range(1, 4):
                g = await claim(client, created, w)
                m = await manifest(c, g)
                report = synthetic_report(g, m) | dict(
                    compilation=dict(
                        status="system_error",
                        program=None,
                        diagnostics="",
                        diagnostics_truncated=False,
                        cpu_time_us=None,
                        memory_peak_bytes=None,
                    ),
                    cases=[],
                    verdict="system_error",
                    failure_code="sandbox_unavailable",
                    run_cpu_time_us=None,
                    run_memory_peak_bytes=None,
                )
                assert (
                    await client.post("/internal/report", json=report, headers=worker_headers(w, g))
                ).status_code == 204
                audit = await c.fetchrow(
                    """SELECT e.state,e.verdict,e.failure_code,
                              e.dead_lettered_at IS NOT NULL AS dead,
                              o.next_attempt_at=e.not_before AS synchronized,
                              extract(epoch FROM e.not_before-e.updated_at)::integer AS delay
                       FROM evaluations e JOIN outbox o ON o.evaluation_id=e.id WHERE e.id=$1""",
                    created.evaluation_id,
                )
                if number == 3:
                    assert tuple(audit)[:4] == (
                        "failed",
                        "system_error",
                        "sandbox_unavailable",
                        True,
                    )
                else:
                    assert tuple(audit) == ("queued", None, None, False, True, 2**number)
                    assert (
                        await client.post(
                            "/internal/claim",
                            json=notice(created.evaluation_id),
                            headers=worker_headers(w),
                        )
                    ).status_code == 204
                    await c.execute(
                        "UPDATE evaluations SET not_before=clock_timestamp() WHERE id=$1",
                        created.evaluation_id,
                    )
            assert (
                await client.post(
                    "/internal/claim", json=notice(created.evaluation_id), headers=worker_headers(w)
                )
            ).status_code == 204
            assert (
                await c.fetchval(
                    "SELECT count(*) FROM judge_attempts WHERE evaluation_id=$1",
                    created.evaluation_id,
                )
                == 3
            )

    asyncio.run(run())


def test_managed_node_timeout_reassigns_once_and_drain_preserves_current_lease(
    postgres_url, tmp_path, monkeypatch
):
    from kf_oj.contracts.judge_nodes import CreateJudgeNode, NodeHeartbeat
    from kf_oj.modules.submissions.cluster import change_node, create_node

    async def run():
        async with fixture(postgres_url, tmp_path, monkeypatch) as (
            client,
            connection,
            _,
            _,
            create,
        ):
            app = client.fixture_app
            heartbeat = NodeHeartbeat.model_validate_json(
                (ROOT / "tests/fixtures/contracts/judge-node-heartbeat.valid.json").read_bytes()
            )
            admin = NodeAdministrator(
                app.state.identity, await registry_admin(app.state.identity, connection)
            )
            async with app.state.sessions() as session:
                first = await create_node(
                    session,
                    admin,
                    CreateJudgeNode(display_name="First node", max_concurrency=1),
                    uuid4(),
                )
                second = await create_node(
                    session,
                    admin,
                    CreateJudgeNode(display_name="Second node", max_concurrency=1),
                    uuid4(),
                )

            def worker(node):
                return {"token": node.node_token, "node_id": str(node.node_id)}

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://testserver"
            ) as api:
                endpoint = f"/api/v1/internal/judge-nodes/{first.node_id}/heartbeat"
                assert (
                    await api.post(endpoint, json=heartbeat.model_dump(mode="json"))
                ).status_code == 401
                for node in (first, second):
                    response = await api.post(
                        f"/api/v1/internal/judge-nodes/{node.node_id}/heartbeat",
                        headers=worker_headers(worker(node)),
                        json=heartbeat.model_dump(mode="json"),
                    )
                    assert response.json() == {"status": "online"}

            created = await create()
            first_worker = worker(first)
            second_worker = worker(second)

            node_policy = json.loads(client.coordinator_config.read_text())["admission"]

            async def claim_next(owner):
                return await client.post(
                    "/internal/claim-next", headers=worker_headers(owner), json=node_policy
                )

            response = await claim_next(first_worker)
            assert response.status_code == 200, response.text
            old = response.json()
            old_manifest = await manifest(connection, old)
            await connection.execute(
                "UPDATE judge_nodes SET last_heartbeat_at=now()-interval '16 seconds' "
                "WHERE node_id=$1",
                first.node_id,
            )
            await connection.execute(
                "UPDATE judge_attempts SET expires_at=now()-interval '1 second' WHERE id=$1",
                UUID(old["binding"]["attempt_id"]),
            )

            for _ in range(100):
                response = await claim_next(second_worker)
                if response.status_code == 200:
                    break
                assert response.status_code == 204, response.text
                await asyncio.sleep(0.05)
            assert response.status_code == 200, response.text
            new = response.json()
            assert new["attempt_number"] == 2
            assert new["binding"]["evaluation_id"] == str(created.evaluation_id)
            assert new["binding"]["fencing_version"] > old["binding"]["fencing_version"]
            assert (
                await connection.fetchval(
                    "SELECT status FROM judge_nodes WHERE node_id=$1", first.node_id
                )
                == "offline"
            )
            assert await connection.fetchval(
                "SELECT interrupted_at IS NOT NULL FROM judge_attempts WHERE id=$1",
                UUID(old["binding"]["attempt_id"]),
            )
            stale = await client.post(
                "/internal/report",
                headers=worker_headers(first_worker, old),
                json=synthetic_report(old, old_manifest),
            )
            assert stale.status_code == 409
            async with app.state.sessions() as session:
                with pytest.raises(NodeConflict) as blocked:
                    await change_node(session, admin, first.node_id, "delete", uuid4())
                assert blocked.value.pending_cleanup == 1
            proof = dict(
                schema_version=1,
                kind="judge.stopped",
                binding=old["binding"],
                cleanup_complete=True,
            )
            assert (
                await client.post(
                    "/internal/stopped", headers=worker_headers(first_worker), json=proof
                )
            ).status_code == 204
            async with app.state.sessions() as session:
                await change_node(session, admin, first.node_id, "delete", uuid4())
            history = await connection.fetch(
                "SELECT actor_id,action,request_id,details FROM judge_node_audit WHERE node_id=$1",
                first.node_id,
            )
            assert {row["action"] for row in history} == {"legacy_create", "legacy_delete"}
            assert all(
                row["actor_id"] == admin.principal.account_id and row["request_id"]
                for row in history
            )
            assert all(
                key not in str(history) for key in (first.node_token, "token_hash", "Authorization")
            )

            another = await create()
            async with app.state.sessions() as session:
                await change_node(session, admin, second.node_id, "drain", uuid4())
            assert (await claim_next(second_worker)).status_code == 204
            assert (
                await client.post(
                    "/internal/renew",
                    headers=worker_headers(second_worker, new),
                    json=new["binding"],
                )
            ).status_code == 200

            await stages(client, second_worker, new)
            report = synthetic_report(new, await manifest(connection, new))
            replies = await asyncio.gather(
                *(
                    client.post(
                        "/internal/report", json=report, headers=worker_headers(second_worker, new)
                    )
                    for _ in range(2)
                )
            )
            assert [reply.status_code for reply in replies] == [204, 204]
            outcome = await connection.fetchrow(
                "SELECT state,verdict,attempts_count FROM evaluations WHERE id=$1",
                created.evaluation_id,
            )
            assert tuple(outcome) == ("finished", "accepted", 2)
            assert await connection.fetchval(
                "SELECT count(*) FROM case_results WHERE evaluation_id=$1", created.evaluation_id
            ) == len(report["cases"])
            assert (await claim_next(second_worker)).status_code == 204
            assert (
                await connection.fetchval(
                    "SELECT state FROM evaluations WHERE id=$1", another.evaluation_id
                )
                == "queued"
            )

    asyncio.run(run())


def test_priority_dispatch_quota_and_managed_language_route(postgres_url, tmp_path, monkeypatch):
    from kf_oj.contracts.judge_nodes import CreateJudgeNode, NodeHeartbeat
    from kf_oj.modules.submissions.cluster import create_node, record_heartbeat

    async def run():
        async with fixture(postgres_url, tmp_path, monkeypatch, recovery_seconds=60) as (
            client,
            connection,
            workers,
            platform,
            _,
        ):
            heartbeat = NodeHeartbeat.model_validate_json(
                (ROOT / "tests/fixtures/contracts/judge-node-heartbeat.valid.json").read_bytes()
            )
            identity = client.fixture_app.state.identity
            admin = NodeAdministrator(identity, await registry_admin(identity, connection))
            async with client.fixture_app.state.sessions() as session:
                node = await create_node(
                    session,
                    admin,
                    CreateJudgeNode(display_name="C++ only", max_concurrency=1),
                    uuid4(),
                )
                await record_heartbeat(
                    session,
                    node.node_id,
                    node.node_token,
                    heartbeat.model_copy(update={"supported_languages": ["cpp20"]}),
                )
            worker = workers[0]  # The static node has no heartbeat labels.
            policy = json.loads(client.coordinator_config.read_text())["admission"]

            app = client.fixture_app
            owners = cycle(
                [
                    await app.state.identity.create_account(
                        f"scheduler_owner_{i}", secrets.token_urlsafe(24)
                    )
                    for i in range(3)
                ]
            )

            async def enqueue(priority):
                created = await app.state.submissions.create(
                    next(owners),
                    CreateSubmission(
                        language="c17",
                        problem_version_id=client.fixture_version,
                        idempotency_key=uuid4(),
                        source="Synthetic priority fixture",
                    ),
                )
                evaluation = created.evaluation_id
                await connection.execute(
                    "UPDATE evaluations SET priority=$2 WHERE id=$1", evaluation, priority
                )
                return str(evaluation)

            async def dispatch(owner=worker):
                return await client.post(
                    "/internal/claim-next", headers=worker_headers(owner), json=policy
                )

            async def take(expected):
                response = await dispatch()
                assert response.status_code == 200, response.text
                binding = response.json()["binding"]
                assert binding["evaluation_id"] == expected
                assert (
                    await client.post(
                        "/internal/cancel",
                        json=notice(expected),
                        headers={"Authorization": "Bearer " + platform},
                    )
                ).status_code == 204
                assert (
                    await client.post(
                        "/internal/stopped",
                        headers=worker_headers(worker),
                        json={
                            "schema_version": 1,
                            "kind": "judge.stopped",
                            "binding": binding,
                            "cleanup_complete": True,
                        },
                    )
                ).status_code == 204

            pending = [await enqueue(priority) for priority in (1, 4, 7, 10)]
            incompatible = {"node_id": str(node.node_id), "token": node.node_token}
            assert (await dispatch(incompatible)).status_code == 204
            for evaluation in reversed(pending):
                await take(evaluation)

            rejudge, normal = await enqueue(1), await enqueue(4)
            for _ in range(8):
                await take(await enqueue(10))
            high = await enqueue(10)
            await take(normal)
            await take(rejudge)
            await take(high)

    asyncio.run(run())


@pytest.mark.parametrize("scenario", ["capacity", "central", "diagnostics"])
def test_dynamic_pull_reserves_each_node_and_fences_policy(
    postgres_url, tmp_path, monkeypatch, scenario
):
    """One real Coordinator and restricted PG roles. Only lease overlap, no sandbox execution."""
    import hashlib

    central = scenario == "central"
    from kf_oj.api.dependencies import current_principal, unsafe_principal

    async def run():
        async with fixture(postgres_url, tmp_path, monkeypatch) as (
            client,
            db,
            workers,
            platform,
            create,
        ):
            app = client.fixture_app

            def coordinator_pid():
                return int(
                    subprocess.check_output(
                        [
                            "systemctl",
                            "--user",
                            "show",
                            client.coordinator_unit,
                            "--property=MainPID",
                            "--value",
                        ]
                    )
                )

            pid = coordinator_pid()
            config = client.coordinator_config.read_bytes()
            admission = json.loads(config)["admission"]
            assert admission["max_concurrent_jobs"] == 1
            admin = await registry_admin(app.state.identity, db)
            app.dependency_overrides[current_principal] = lambda: admin
            app.dependency_overrides[unsafe_principal] = lambda: admin
            owner = await app.state.identity.create_account(
                "second_owner", secrets.token_urlsafe(24)
            )
            head_job = await create("cpp20" if central else "c17")
            next_job = await app.state.submissions.create(
                owner,
                CreateSubmission(
                    problem_version_id=client.fixture_version,
                    language="c17",
                    idempotency_key=uuid4(),
                    source="lease overlap fixture",
                ),
            )
            await db.execute("UPDATE judge_router SET mode='dynamic'")
            head = "/internal/operations/judges"
            operator = {"Authorization": "Bearer " + platform}
            assert (await client.head(head, headers=operator)).status_code == 503
            assert (
                await client.post(
                    "/internal/claim-next", headers=worker_headers(workers[0]), json=admission
                )
            ).status_code == 409
            fixtures = ROOT / "tests/fixtures/contracts"
            path = "/api/v1/admin/judge-nodes"
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://testserver"
            ) as api:

                async def enroll(slots=1, *, small=False, diagnostics=False):
                    reg = json.loads((fixtures / "judge-node-register.valid.json").read_text())
                    token = secrets.token_hex(32)
                    reg.update(
                        worker_id=str(uuid4()),
                        instance_id=str(uuid4()),
                        registration_id=str(uuid4()),
                        new_token_hash=hashlib.sha256(token.encode()).hexdigest(),
                    )
                    cap = reg["capabilities"]
                    cap.update(
                        capacity_slots=slots,
                        factory_max_runs=slots,
                        admission=admission | dict(max_concurrent_jobs=slots, prefetch=slots),
                    )
                    if diagnostics:
                        multi = json.loads(
                            (
                                fixtures.parent / "contracts-v2/judge-admission.valid.json"
                            ).read_text()
                        )
                        multi["capabilities"] = multi["capabilities"][:2]
                        multi["checker_modes"] = []
                        cap.update(
                            admission=dict(
                                schema_version=2, legacy=cap["admission"], multi_runtime=multi
                            ),
                            manifest_versions=[1, 2],
                            supported_actions=["sandbox_smoke", "config_summary"],
                        )
                    if small:
                        cap["admission"]["compile_ceiling"] = admission["compile_ceiling"] | {
                            "memory_bytes": 536870911
                        }
                    cap["resource_budget"].update(
                        cpu_millicores=1000 * slots, memory_bytes=536870912 * slots
                    )
                    ticket = await api.post(
                        "/api/v1/admin/judge-node-enrollments",
                        json={
                            "template": {k: reg[k] for k in ("region", "tags", "capabilities")}
                            | {"max_weight": 150}
                        },
                    )
                    assert ticket.status_code == 201, ticket.text
                    result = await api.post(
                        "/api/v1/internal/judge-nodes/register",
                        json=reg,
                        headers={"Authorization": "Bearer " + ticket.json()["ticket"]},
                    )
                    assert result.status_code == 201, result.text
                    headers = {
                        "Authorization": "Bearer " + token,
                        "X-Judge-Node-ID": reg["worker_id"],
                        "X-Judge-Session-Epoch": "1",
                    }
                    pull = dict(
                        control_version=2,
                        instance_id=reg["instance_id"],
                        capability_digest=result.json()["capability_digest"],
                        applied_policy_revision=1,
                        slot_index=0,
                        claim_request_id=str(uuid4()),
                        wait_ms=0,
                    )
                    return headers, pull

                async def heartbeat(node, seq, rev):
                    h, p = node
                    pulse = json.loads(
                        (fixtures / "judge-node-pulse.valid-dynamic.json").read_text()
                    )
                    pulse.update(
                        heartbeat_seq=seq,
                        session_epoch=int(h["X-Judge-Session-Epoch"]),
                        applied_policy_revision=rev,
                        instance_id=p["instance_id"],
                        capability_digest=p["capability_digest"],
                    )
                    res = await api.post(
                        f"/api/v1/internal/judge-nodes/{h['X-Judge-Node-ID']}/heartbeat-v2",
                        json=pulse,
                        headers=h,
                    )
                    assert res.status_code == 200, res.text
                    return res.json()["policy"]

                async def pull(node, **changes):
                    return await client.post(
                        "/internal/router/pull", headers=node[0], json=node[1] | changes
                    )

                async def policy(node, revision, mode, expected=200, **changes):
                    body = (
                        dict(
                            session_epoch=1,
                            request_id=str(uuid4()),
                            expected_revision=revision,
                            desired_mode=mode,
                            max_concurrency=1,
                            tags=["red"],
                            workload="any",
                            allowed_languages=[],
                            reason="controlled dispatch check",
                        )
                        | changes
                    )
                    res = await api.patch(f"{path}/{node[0]['X-Judge-Node-ID']}/policy", json=body)
                    assert res.status_code == expected, res.text

                async def capacity():
                    res = await api.get(path + "/v2")
                    assert res.status_code == 200, res.text
                    return res.json()

                if scenario != "capacity":
                    from kf_oj.infra.coordinator import CoordinatorControl

                    app.state.coordinator = CoordinatorControl(str(client.base_url), platform)
                    if scenario == "diagnostics":
                        await _remote_controls(client, db, api, enroll, heartbeat, pull, policy)
                        return
                    await _central_matching(
                        client,
                        db,
                        api,
                        create,
                        head_job,
                        next_job,
                        enroll,
                        heartbeat,
                        pull,
                        policy,
                        capacity,
                    )
                    return

                a = await enroll()
                await heartbeat(a, 1, 1)
                assert (await capacity())["ready_slots"] == 1
                # Simulate consecutive five-minute samples without waiting. Both
                # submissions are due. Pending rejudge dispatch is a separate signal.
                await db.execute("""UPDATE evaluations SET not_before=now()-interval '20 minutes';
                    INSERT INTO rejudge_jobs (id,trigger,filters,created_by,reason,total_count,
                        enqueued_count,completed_count,skipped_count,status,created_at,dispatch_after)
                    SELECT gen_random_uuid(),'manual_batch','{}',id,'health',2,0,0,0,'queued',
                        now()-interval '20 minutes',now()-interval '20 minutes'
                    FROM accounts WHERE is_administrator LIMIT 1""")
                sample = await _queue_health(db)
                assert not sample["stalled"] and sample["rejudge_pending"] == 2
                sample["sampled"] -= 300
                # Retrying without enqueuing any target does not count as progress.
                await db.execute("UPDATE rejudge_jobs SET dispatch_after=now()-interval '1 second'")
                overdue = await _queue_health(db, sample)
                assert overdue["stalled"] and len(overdue["queues"]) == 2
                assert all(q["stalled"] for q in overdue["queues"])
                first = await pull(a)
                assert first.status_code == 200, first.text
                assert (await pull(a)).status_code == 409
                assert (await capacity())["free_slots"] == 0
                busy = await _queue_health(db, sample)
                assert not busy["stalled"] and busy["v2_ready_slots"] == 1
                async with app.state.sessions() as session:
                    assert await judge_group_available(
                        session, "red", [client.fixture_version], app.state.settings.judge_admission
                    )
                request_key = {
                    k: a[1][k] for k in ("control_version", "instance_id", "claim_request_id")
                }
                reconciled = await client.post(
                    "/internal/router/reconcile", headers=a[0], json=request_key
                )
                assert reconciled.json()["binding"] == first.json()["binding"]
                assert "lease_token" not in reconciled.text
                binding = first.json()["binding"]
                manifest_url = (
                    f"/api/v1/internal/evaluations/{binding['evaluation_id']}"
                    f"/attempts/{binding['attempt_id']}/manifest"
                )
                access = {
                    "X-Worker-ID": binding["worker_id"],
                    "X-Fencing-Version": str(binding["fencing_version"]),
                    "Authorization": "Bearer " + first.json()["lease_token"],
                    "X-Node-Token": a[0]["Authorization"].split()[1],
                }
                assert (await api.get(manifest_url, headers=access)).status_code == 404
                access["X-Judge-Session-Epoch"] = "1"
                assert (await api.get(manifest_url, headers=access)).status_code == 200
                assert (await client.head(head, headers=operator)).status_code == 204
                b = await enroll()
                await heartbeat(b, 1, 1)
                assert (await capacity())["ready_slots"] == 2
                progress = await _queue_health(db, sample)
                assert [q["rejudge_dispatch"] for q in progress["queues"] if q["stalled"]] == [True]
                assert any(q["last_grant"] and not q["stalled"] for q in progress["queues"])
                await db.execute("UPDATE rejudge_jobs SET enqueued_count=1,status='running'")
                advanced = await _queue_health(db, sample)
                assert advanced["rejudge_pending"] == 1 and not advanced["stalled"]
                await policy(a, 1, "draining")
                await policy(a, 1, "online", 409)
                assert (await heartbeat(a, 2, 1))["desired_mode"] == "drain"
                assert (await capacity())["ready_slots"] == 1
                await policy(b, 1, "online", 422, max_concurrency=2)
                await policy(b, 1, "online", 422, tags=["unapproved"])
                await policy(b, 1, "online", workload="contest_only")
                assert (await pull(b)).status_code == 409
                await heartbeat(b, 2, 2)
                assert (await pull(b, applied_policy_revision=2)).status_code == 204
                await policy(b, 2, "online", allowed_languages=["cpp20"])
                await heartbeat(b, 3, 3)
                assert (await pull(b, applied_policy_revision=3)).status_code == 204
                await policy(b, 3, "online", allowed_languages=["c17"])
                await heartbeat(b, 4, 4)
                second = await pull(b, applied_policy_revision=4)
                assert second.status_code == 200, second.text
                assert (
                    await db.fetchval("""SELECT count(DISTINCT worker_id) FROM judge_attempts
                    WHERE expires_at>now() AND revoked_at IS NULL
                    AND cleanup_complete IS DISTINCT FROM true
                    AND reserved_helpers=1 AND reserved_cpu_millicores=1000
                    AND reserved_memory_bytes=536870912""")
                    == 2
                )
                assert client.coordinator_config.read_bytes() == config
                assert pid == coordinator_pid() > 0
                print("overlap", pid, hashlib.sha256(config).hexdigest())
                assert (await capacity())["free_slots"] == 0
                await policy(b, 4, "maintenance")
                assert (await client.head(head, headers=operator)).status_code == 503
                assert (
                    await pull(b, applied_policy_revision=4, claim_request_id=str(uuid4()))
                ).status_code == 409
                grant = first.json()
                h = a[0] | {"X-Lease-Token": grant["lease_token"]}
                assert (
                    await client.post("/internal/renew", headers=h, json=grant["binding"])
                ).status_code == 200
                assert (
                    await client.post(
                        "/internal/renew",
                        headers=h | {"X-Judge-Session-Epoch": "2"},
                        json=grant["binding"],
                    )
                ).status_code == 409
                assert (
                    await db.fetchval(
                        "SELECT count(*) FROM judge_node_audit WHERE action='policy'"
                        " AND actor_id=$1",
                        admin.account_id,
                    )
                    == 5
                )
                assert (
                    await db.fetchval(
                        "SELECT count(*) FROM judge_node_audit WHERE action='policy_applied'"
                    )
                    == 3
                )
                c = await enroll(2)
                await heartbeat(c, 1, 1)
                third_owner = await app.state.identity.create_account(
                    "third_owner", secrets.token_urlsafe(24)
                )
                await app.state.submissions.create(
                    third_owner,
                    CreateSubmission(
                        problem_version_id=client.fixture_version,
                        language="c17",
                        idempotency_key=uuid4(),
                        source="shrink fixture",
                    ),
                )
                third = await pull(c, slot_index=1)
                assert third.status_code == 200, third.text
                await policy(c, 1, "online")
                await heartbeat(c, 2, 2)
                assert (await capacity())["free_slots"] == 0
                assert (
                    await pull(c, applied_policy_revision=2, claim_request_id=str(uuid4()))
                ).status_code == 204
                # A disconnected, expired attempt leaves its original reservation behind
                # even after recovery has detached it from the evaluation.
                await db.execute(
                    "UPDATE judge_node_sessions SET heartbeat_at=now()-interval '16 seconds' "
                    "WHERE node_id=$1",
                    UUID(binding["worker_id"]),
                )
                await db.execute(
                    "UPDATE judge_nodes SET last_heartbeat_at=now()-interval '16 seconds' "
                    "WHERE node_id=$1",
                    UUID(binding["worker_id"]),
                )
                await db.execute(
                    "UPDATE judge_attempts SET expires_at=now()-interval '1 second' WHERE id=$1",
                    UUID(binding["attempt_id"]),
                )
                for _ in range(100):
                    if await db.fetchval(
                        "SELECT interrupted_at FROM judge_attempts WHERE id=$1",
                        UUID(binding["attempt_id"]),
                    ):
                        break
                    await asyncio.sleep(0.05)
                old = next(
                    n for n in (await capacity())["nodes"] if n["worker_id"] == binding["worker_id"]
                )
                assert old["inflight"] == 0 and old["reservations"] == 1
                assert old["free_memory_bytes"] == old["free_cpu_millicores"] == 0
                assert (await api.get(manifest_url, headers=access)).status_code == 404
                await policy(c, 2, "disabled")
                # With no stage started, revoke only an acknowledged, bound
                # grant. Cleanup still needs the ordinary stopped report.
                grant = second.json()
                headers = b[0] | {"X-Lease-Token": grant["lease_token"]}
                abandon = dict(
                    control_version=2, binding=grant["binding"], reason="manifest_unavailable"
                )
                endpoint = "/internal/router/abandon"
                assert (
                    await client.post(endpoint, headers=headers, json=abandon)
                ).status_code == 409
                assert (
                    await client.post("/internal/renew", headers=headers, json=grant["binding"])
                ).status_code == 200
                assert (
                    await client.post(
                        endpoint, headers=headers | {"X-Judge-Session-Epoch": "2"}, json=abandon
                    )
                ).status_code == 409
                for _ in range(2):
                    assert (
                        await client.post(endpoint, headers=headers, json=abandon)
                    ).status_code == 204
                assert (
                    await client.post("/internal/renew", headers=headers, json=grant["binding"])
                ).status_code == 409
                row = await db.fetchrow(
                    """SELECT state,failure_code,health_event,cleanup_complete IS TRUE
                    FROM evaluations e JOIN judge_attempts a ON a.id=e.current_attempt_id
                    WHERE a.id=$1""",
                    UUID(grant["binding"]["attempt_id"]),
                )
                assert tuple(row) == ("cancelling", "artifact_unavailable", "shared", False)
                for node, response in ((a, first), (b, second), (c, third)):
                    binding = response.json()["binding"]
                    assert (
                        await client.post(
                            "/internal/cancel",
                            json=notice(binding["evaluation_id"]),
                            headers=operator,
                        )
                    ).status_code == 204
                    assert (
                        await client.post(
                            "/internal/stopped",
                            headers=node[0],
                            json={
                                "schema_version": 1,
                                "kind": "judge.stopped",
                                "binding": binding,
                                "cleanup_complete": True,
                            },
                        )
                    ).status_code == 204
                assert not await db.fetchval(
                    "SELECT count(*) FROM judge_attempts WHERE cleanup_complete IS NOT TRUE"
                )

                assert (await capacity())["ready_slots"] == 0

    asyncio.run(run())


async def _queue_health(db, previous=None):
    sql = (ROOT / "deploy/ops/healthcheck-kf.sql").read_text()
    sql = sql.replace(":'previous'", "$1").replace(":'max_wait'", "600").replace(":'since'", "0")
    row = await db.fetchrow(sql, json.dumps(previous or {}))
    return json.loads(row[3])


async def _central_matching(
    client, db, api, create, head_job, next_job, enroll, heartbeat, pull, policy, capacity
):
    """Restricted-role HTTP acceptance. No sandbox execution or performance claims."""
    # The compile stage requires 512 MiB, one byte beyond this node's ceiling.
    small = await enroll(small=True)
    await heartbeat(small, 1, 1)
    await policy(small, 1, "online", weight=150)
    await heartbeat(small, 2, 2)
    assert (await pull(small, applied_policy_revision=2)).status_code == 204
    app = client.fixture_app
    async with app.state.sessions() as session:
        assert not await judge_group_available(
            session, "red", [client.fixture_version], app.state.settings.judge_admission
        )
    assert not await db.fetchval("SELECT count(*) FROM judge_attempts")
    await policy(small, 2, "disabled")
    fast, other = await enroll(2), await enroll()
    for node, weight, slots in ((fast, 150, 2), (other, 100, 1)):
        await heartbeat(node, 1, 1)
        await policy(node, 1, "online", 422, weight=151)
        await policy(
            node, 1, "online", weight=weight, max_concurrency=slots, allowed_languages=["c17"]
        )
        await heartbeat(node, 2, 2)
        node[1]["applied_policy_revision"] = 2

    async def strategy(value):
        current = await capacity()
        result = await api.patch(
            "/api/v1/admin/judge-router/strategy",
            json=dict(
                strategy=value,
                expected_revision=current["router_revision"],
                request_id=str(uuid4()),
                reason="controlled strategy change",
            ),
        )
        assert result.status_code == 204, result.text

    async def status():
        return next(
            n for n in (await capacity())["nodes"] if n["worker_id"] == fast[0]["X-Judge-Node-ID"]
        )

    async def take(node, slot=0):
        return await pull(node, claim_request_id=str(uuid4()), wait_ms=500, slot_index=slot)

    async def compete():
        # Make work due only after two slot collisions demonstrate both workers
        # are actually waiting. HTTP start order cannot establish that condition.
        job = next_job.evaluation_id
        await db.execute(
            "UPDATE evaluations SET not_before=now()+interval '1 hour' WHERE id=$1", job
        )
        pulls = {asyncio.create_task(take(node)) for node in (fast, other) for _ in range(2)}
        try:
            for _ in range(2):
                completed, _ = await asyncio.wait(pulls, return_when=asyncio.FIRST_COMPLETED)
                task = next(iter(completed))
                pulls.remove(task)
                assert task.result().status_code == 409
            await db.execute("UPDATE evaluations SET not_before=now() WHERE id=$1", job)
            results = await asyncio.gather(*pulls)
            assert sorted(r.status_code for r in results) == [200, 204]
            return next(r for r in results if r.status_code == 200)
        finally:
            for task in pulls:
                task.cancel()
            await asyncio.gather(*pulls, return_exceptions=True)

    async def fail(node, response):
        assert response.status_code == 200, response.text
        grant = response.json()
        report = synthetic_report(grant, await manifest(db, grant)) | dict(
            compilation=dict(
                status="system_error",
                program=None,
                diagnostics="",
                diagnostics_truncated=False,
                cpu_time_us=None,
                memory_peak_bytes=None,
            ),
            cases=[],
            verdict="system_error",
            failure_code="sandbox_unavailable",
            run_cpu_time_us=None,
            run_memory_peak_bytes=None,
        )
        for _ in range(2):
            result = await client.post(
                "/internal/report",
                json=report,
                headers=node[0] | {"X-Lease-Token": grant["lease_token"]},
            )
            assert result.status_code == 204, result.text
        await db.execute(
            "UPDATE evaluations SET not_before=now() WHERE id=$1",
            UUID(grant["binding"]["evaluation_id"]),
        )

    assert (await capacity())["strategy"] == "observe"
    await strategy("score")
    # Both pulls can take the second job but neither can take the C++ head.
    winner = await compete()
    assert winner.json()["binding"]["worker_id"] == fast[0]["X-Judge-Node-ID"]
    assert winner.json()["binding"]["evaluation_id"] == str(next_job.evaluation_id)
    assert (
        await db.fetchval(
            "SELECT attempts_count FROM evaluations WHERE id=$1", head_job.evaluation_id
        )
        == 0
    )
    await fail(fast, winner)
    assert (await status())["health_score"] == 90
    retry = await compete()
    assert retry.json()["binding"]["worker_id"] == other[0]["X-Judge-Node-ID"]
    assert retry.json()["binding"]["evaluation_id"] == str(next_job.evaluation_id)
    await fail(other, retry)
    await fail(fast, await take(fast))
    ordinary = await create()
    await fail(fast, await take(fast))
    opened = await status()
    assert opened["circuit"] == "open" and opened["failures"] == 3 and opened["ready_slots"] == 0
    assert (await take(fast)).status_code == 204
    url = f"/api/v1/admin/judge-nodes/{opened['worker_id']}/reset-circuit"
    change = dict(
        request_id=str(uuid4()),
        session_epoch=1,
        policy_revision=2,
        health_revision=opened["health_revision"],
        reason="controlled recovery",
    )
    assert (await api.post(url, json=change | {"health_revision": 1})).status_code == 409
    for _ in range(2):
        result = await api.post(url, json=change)
        assert result.status_code == 204, result.text
    assert (await status())["circuit"] == "half_open"
    await strategy("fair")
    # The existing priority test exercises all eight increments. Here we check
    # consumption by the new path while a second, compatible contest job is due.
    app = client.fixture_app
    actor = await app.state.identity.create_account("urgent_owner", secrets.token_urlsafe(24))
    urgent = await app.state.submissions.create(
        actor,
        CreateSubmission(
            problem_version_id=client.fixture_version,
            language="c17",
            idempotency_key=uuid4(),
            source="synthetic priority fixture",
        ),
    )
    await db.execute("UPDATE evaluations SET priority=7 WHERE id=$1", urgent.evaluation_id)
    await db.execute("UPDATE judge_dispatch_lanes SET skipped=8 WHERE priority=4")
    probe, blocked = await asyncio.gather(take(fast), take(fast, 1))
    assert (probe.status_code, blocked.status_code) == (200, 204)
    assert (await status())["probe_busy"]
    grant = probe.json()
    assert grant["binding"]["evaluation_id"] == str(ordinary.evaluation_id)
    assert await db.fetchval("SELECT skipped FROM judge_dispatch_lanes WHERE priority=4") == 0
    assert (
        await db.fetchval(
            "SELECT attempts_count FROM evaluations WHERE id=$1", urgent.evaluation_id
        )
        == 0
    )
    headers = fast[0] | {"X-Lease-Token": grant["lease_token"]}
    for seq, stage, index in [(1, "compiling", None), (2, "running", 0), (3, "running", 1)]:
        result = await client.post(
            "/internal/stage",
            headers=headers,
            json=dict(
                schema_version=1,
                kind="judge.stage",
                binding=grant["binding"],
                sequence=seq,
                stage=stage,
                case_index=index,
            ),
        )
        assert result.status_code == 204, result.text
    report = synthetic_report(grant, await manifest(db, grant), "wrong_answer")
    result = await client.post("/internal/report", headers=headers, json=report)
    assert result.status_code == 204, result.text
    restored = await status()
    assert restored["circuit"] == "closed" and restored["health_score"] == 50
    assert restored["reservations"] == 0 and restored["ready_slots"] == 2


async def _remote_controls(client, db, api, enroll, heartbeat, pull, policy):
    # Real restricted roles, synthetic control receipts only. Never invoke the factory.
    async def snapshot(node):
        response = await api.get(f"/api/v1/admin/judge-nodes/{node[0]['X-Judge-Node-ID']}/snapshot")
        assert response.status_code == 200, response.text
        return response.json()

    legacy = await enroll()
    await heartbeat(legacy, 1, 1)
    grant = (await pull(legacy)).json()
    await policy(legacy, 1, "draining")
    target = (await snapshot(legacy))["outstanding"][0]
    base = f"/api/v1/admin/judge-nodes/{legacy[0]['X-Judge-Node-ID']}"
    change = dict(
        request_id=str(uuid4()), session_epoch=1, expected_revision=2, reason="maintenance"
    )
    assert (
        await api.post(base + "/commands", json=change | dict(action="factory_health"))
    ).status_code == 422
    cleanup = change | dict(
        request_id=str(uuid4()),
        action="force_cleanup",
        confirm_cleanup=True,
        cleanup=target["target"],
        expected_expiry=target["expires_at"],
    )
    coordinator = client.fixture_app.state.coordinator
    client.fixture_app.state.coordinator = None
    assert (await api.post(base + "/commands", json=cleanup)).status_code == 503
    client.fixture_app.state.coordinator = coordinator
    lookup = base + "/commands/" + cleanup["request_id"]
    assert (await api.get(lookup)).json()["status"] == "accepted"
    res = await api.post(base + "/commands", json=cleanup)
    assert res.status_code == 200, res.text
    assert (await api.post(base + "/commands", json=cleanup)).json() == res.json()
    assert len((await snapshot(legacy))["commands"]) == 1
    assert res.json()["status"] == "running"
    assert (await snapshot(legacy))["nodes"][0]["reservations"] == 1
    stop = dict(
        schema_version=1, kind="judge.stopped", binding=grant["binding"], cleanup_complete=True
    )
    assert (await client.post("/internal/stopped", headers=legacy[0], json=stop)).status_code == 204
    assert (await snapshot(legacy))["commands"][0]["status"] == "succeeded"

    # The wait owns no transaction or slot. The same command can be delivered by
    # heartbeat and poll, but a second waiter may not enter this session.
    reader = await enroll(diagnostics=True)
    await heartbeat(reader, 1, 1)
    h, registration = reader
    node_id = h["X-Judge-Node-ID"]
    path = f"/api/v1/internal/judge-nodes/{node_id}"
    admin = f"/api/v1/admin/judge-nodes/{node_id}"
    query = dict(
        control_version=2,
        session_epoch=1,
        received_seq=0,
        wait_ms=4000,
        instance_id=registration["instance_id"],
    )
    waiter = asyncio.create_task(api.post(path + "/control/poll", headers=h, json=query))
    async with asyncio.timeout(3):
        while not await db.fetchval(
            "SELECT poll_id FROM judge_node_sessions WHERE node_id=$1", UUID(node_id)
        ):
            await asyncio.sleep(0)
    assert (await api.post(path + "/control/poll", headers=h, json=query)).status_code == 409
    change_id = str(uuid4())
    result = await api.post(
        admin + "/commands",
        json=dict(
            request_id=change_id,
            session_epoch=1,
            expected_revision=1,
            action="config_summary",
            reason="check limits",
        ),
    )
    assert result.status_code == 202, result.text
    command = result.json()["command"]
    assert (await waiter).json() == command
    pulse = json.loads(
        (ROOT / "tests/fixtures/contracts/judge-node-pulse.valid-dynamic.json").read_text()
    )
    pulse.update(
        heartbeat_seq=2,
        instance_id=query["instance_id"],
        capability_digest=registration["capability_digest"],
    )
    assert (await api.post(path + "/heartbeat-v2", headers=h, json=pulse)).json()[
        "command"
    ] == command
    ack = {
        k: v
        for k, v in command.items()
        if k not in ("language", "expires_at_ms", "health_revision", "cleanup")
    }
    ack.update(executor="worker", status="running", diagnostic=None)
    sender = h | {"X-Judge-Instance-ID": query["instance_id"]}
    assert (await api.post(path + "/control/receipts", headers=sender, json=ack)).status_code == 204
    ack.update(
        status="succeeded",
        diagnostic=dict(
            control_version=2,
            stage="config",
            elapsed_ms=1,
            error_code=None,
            language=None,
            image_matches=None,
            remaining_lifetime_seconds=None,
            remaining_requests=None,
        ),
    )
    assert (await api.post(path + "/control/receipts", headers=sender, json=ack)).status_code == 204
    response = await api.get(admin + "/commands/" + change_id)
    assert response.json()["configuration"]["capacity_slots"] == 1
    assert "token" not in response.text and h["Authorization"].split()[1] not in response.text
    await policy(reader, 1, "disabled")

    node = await enroll(diagnostics=True)
    headers, p = node
    worker = headers["X-Judge-Node-ID"]
    base = f"/api/v1/admin/judge-nodes/{worker}"
    channel = f"/api/v1/internal/judge-nodes/{worker}/control"
    await heartbeat(node, 1, 1)
    await policy(node, 1, "maintenance")
    await heartbeat(node, 2, 2)
    change.update(request_id=str(uuid4()), action="sandbox_smoke", language="c17")
    assert (
        await api.post(base + "/commands", json=change | dict(action="shell"))
    ).status_code == 422
    response = await api.post(base + "/commands", json=change)
    assert response.status_code == 202, response.text
    cmd = response.json()["command"]
    assert (await api.post(base + "/commands", json=change)).json()["command"] == cmd
    poll = dict(
        control_version=2, instance_id=p["instance_id"], session_epoch=1, received_seq=0, wait_ms=0
    )
    assert (
        await api.post(channel + "/poll", headers=headers, json=poll | dict(session_epoch=2))
    ).status_code == 409
    assert (await api.post(channel + "/poll", headers=headers, json=poll)).json() == cmd
    assert (
        await api.post(channel + "/poll", headers=headers, json=poll | dict(received_seq=1))
    ).status_code == 204
    receipt = {
        k: v
        for k, v in cmd.items()
        if k not in ("language", "expires_at_ms", "health_revision", "cleanup")
    }
    receipt.update(executor="worker", status="running", diagnostic=None)
    sender = headers | {"X-Judge-Instance-ID": p["instance_id"]}
    for expected in (204, 409):
        assert (
            await api.post(channel + "/receipts", headers=sender, json=receipt)
        ).status_code == expected
    for expected in (204, 409):
        res = await client.post("/internal/diagnostics/start", headers=headers, json=cmd)
        assert res.status_code == expected, res.text
    proof = dict(
        control_version=2, command=cmd, factory_config_digest="d" * 64, cleanup_complete=False
    )
    assert (
        await client.post("/internal/diagnostics/finish", headers=headers, json=proof)
    ).status_code == 409
    await policy(node, 2, "online")
    await heartbeat(node, 3, 3)
    view = await snapshot(node)
    assert view["nodes"][0]["blocked_by"] == "diagnostic_busy" and view["ready_slots"] == 0
    assert (await client.get("/internal/diagnostics/pending", headers=headers)).json() == cmd
    # Recover solely from the server with a fresh session and diagnostics off.
    # No old receipt, command journal or execution permit is available.
    registration = json.loads(
        (ROOT / "tests/fixtures/contracts/judge-node-register.valid.json").read_text()
    )
    del registration["new_token_hash"]
    registration.update(
        worker_id=worker,
        auth_mode="resume",
        instance_id=str(uuid4()),
        registration_id=str(uuid4()),
        previous_epoch=1,
        capabilities=view["nodes"][0]["capabilities"] | {"supported_actions": []},
    )
    await db.execute(
        "UPDATE judge_node_sessions SET heartbeat_at=now()-interval '16 seconds' WHERE node_id=$1",
        UUID(worker),
    )
    takeover = await api.post(
        "/api/v1/internal/judge-nodes/register", headers=headers, json=registration
    )
    assert takeover.status_code == 200, takeover.text
    fresh = headers | {"X-Judge-Session-Epoch": "2"}
    restarted = (
        fresh,
        p
        | dict(
            instance_id=registration["instance_id"],
            capability_digest=takeover.json()["capability_digest"],
            applied_policy_revision=3,
        ),
    )
    await heartbeat(restarted, 1, 3)
    assert (await snapshot(restarted))["ready_slots"] == 0
    assert (await client.get("/internal/diagnostics/pending", headers=fresh)).json() == cmd
    assert (
        await client.post("/internal/diagnostics/start", headers=fresh, json=cmd)
    ).status_code == 409
    proof["cleanup_complete"] = True
    assert (
        await client.post("/internal/diagnostics/finish", headers=headers, json=proof)
    ).status_code == 409
    assert (
        await client.post(
            "/internal/diagnostics/finish",
            headers=fresh,
            json=proof | {"factory_config_digest": "a" * 64},
        )
    ).status_code == 409
    assert (await snapshot(restarted))["ready_slots"] == 0
    assert (
        await client.post("/internal/diagnostics/finish", headers=fresh, json=proof)
    ).status_code == 204
    assert (await snapshot(restarted))["ready_slots"] == 1
    assert (await pull(restarted)).status_code == 200
    assert (await api.post(channel + "/receipts", headers=sender, json=receipt)).status_code == 409
    audit = await api.get(base + "/audit")
    assert "shell" not in audit.text and headers["Authorization"].split()[1] not in audit.text
    assert any(e["code"] == "invalid_request" for e in audit.json())
    events = {e["action"] for e in audit.json() if e["request_id"] == cmd["command_id"]}
    assert {
        "command_accepted",
        "command_replay",
        "command_delivered",
        "command_running",
        "receipt_replay",
        "command_unknown",
    } <= events
