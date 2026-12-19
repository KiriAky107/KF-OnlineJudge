"""One PostgreSQL lifecycle, without a Coordinator, sleeps, or execution privileges."""

import asyncio
import hashlib
import json
import secrets
from pathlib import Path
from uuid import uuid4

import httpx
from conftest import connect
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import create_async_engine
from test_maintenance_authority import set_administrator

from kf_oj.api.dependencies import current_principal, unsafe_principal
from kf_oj.api.v1.admin_judges import router, worker_router
from kf_oj.core.settings import Settings
from kf_oj.infra.db.session import build_session_factory
from kf_oj.infra.redis import RedisServices
from kf_oj.modules.identity.service import IdentityService

FIXTURES = Path(__file__).resolve().parents[2] / "tests/fixtures/contracts"


async def registry_admin(identity, db):
    password = secrets.token_urlsafe(24)
    account = await identity.create_account("registry_admin", password)
    await set_administrator(db, account.account_id, True)
    return (await identity.login(account.username, password, peer="registry-test")).principal


def test_registration_replay_takeover_and_shadow_only(postgres_url):
    async def run():
        db = await connect(postgres_url)
        engine = create_async_engine(
            postgres_url, connect_args={"server_settings": {"role": "kf_oj_platform"}}
        )
        app = FastAPI()
        app.include_router(router)
        app.include_router(worker_router)
        app.state.sessions = build_session_factory(engine)
        app.state.settings = Settings(
            _env_file=None,
            environment="test",
            judge_admission=json.loads((FIXTURES / "judge-admission.valid.json").read_text()),
        )
        app.state.redis = RedisServices(app.state.settings)
        app.state.redis.budget_sessions = app.state.sessions
        try:
            app.state.identity = IdentityService(app.state.sessions)
            admin = await registry_admin(app.state.identity, db)
            app.dependency_overrides[current_principal] = lambda: admin
            app.dependency_overrides[unsafe_principal] = lambda: admin
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as api:
                reg = json.loads((FIXTURES / "judge-node-register.valid.json").read_text())
                token = secrets.token_hex(32)
                reg["new_token_hash"] = hashlib.sha256(token.encode()).hexdigest()
                ticket = await api.post(
                    "/admin/judge-node-enrollments",
                    json={"template": {k: reg[k] for k in ("region", "tags", "capabilities")}},
                )
                assert ticket.status_code == 201
                enroll = {"Authorization": "Bearer " + ticket.json()["ticket"]}
                auth = {"Authorization": "Bearer " + token}
                path = "/internal/judge-nodes/register"
                pulse_path = f"/internal/judge-nodes/{reg['worker_id']}/heartbeat-v2"
                view = "/admin/judge-nodes/v2"
                assert (
                    await api.post(path, json=reg | {"tags": ["extra"]}, headers=enroll)
                ).status_code == 422
                # The ticket allows two retries. A narrower worker cannot claim even
                # attempt one, and refusal must leave the ticket usable.
                cap = reg["capabilities"]
                short = cap | {"admission": cap["admission"] | {"max_retries": 0}}
                refused = await api.post(path, json=reg | {"capabilities": short}, headers=enroll)
                assert refused.status_code == 412
                assert refused.json() == json.loads(
                    (FIXTURES / "judge-registration-retry-mismatch.valid.json").read_text()
                )
                first, again = await asyncio.gather(
                    *(api.post(path, json=reg, headers=enroll) for _ in range(2))
                )
                assert sorted([first.status_code, again.status_code]) == [200, 201]
                assert first.json() == again.json()
                assert (await api.get(view)).json()["ready_slots"] == 0
                other = reg | {"worker_id": str(uuid4())}
                assert (await api.post(path, json=other, headers=enroll)).status_code == 401
                resume = reg | {"auth_mode": "resume"}
                del resume["new_token_hash"]
                assert (await api.post(path, json=resume, headers=auth)).json() == first.json()
                pulse = json.loads((FIXTURES / "judge-node-pulse.valid.json").read_text())
                assert (await api.post(pulse_path, json=pulse, headers=enroll)).status_code == 401
                accepted = await api.post(pulse_path, json=pulse, headers=auth)
                assert accepted.status_code == 200
                assert (
                    await api.post(pulse_path, json=pulse, headers=auth)
                ).json() == accepted.json()
                snapshot = (await api.get(view)).json()
                assert snapshot["ready_slots"] == snapshot["free_slots"] == 1
                assert snapshot["nodes"][0]["reservations"] == 0
                assert token not in str(snapshot) and reg["new_token_hash"] not in str(snapshot)
                conflict = pulse | {"local_draining": True}
                assert (await api.post(pulse_path, json=conflict, headers=auth)).status_code == 409
                drain = conflict | {"heartbeat_seq": 2}
                assert (await api.post(pulse_path, json=drain, headers=auth)).status_code == 200
                assert (await api.get(view)).json()["ready_slots"] == 0
                takeover = resume | {
                    "registration_id": str(uuid4()),
                    "instance_id": str(uuid4()),
                    "previous_epoch": 1,
                }
                assert (await api.post(path, json=takeover, headers=auth)).status_code == 409
                await db.execute(
                    "UPDATE judge_node_sessions SET heartbeat_at=now()-interval '15 seconds'"
                )
                assert (await api.get(view)).json()["nodes"][0]["blocked_by"] == "stale"
                expired = await api.post(path, json=resume, headers=auth)
                assert expired.status_code == 410
                assert expired.json() == json.loads(
                    (FIXTURES / "judge-registration-expired.valid.json").read_text()
                )
                assert (
                    await api.post(path, json=resume | {"hostname": "different"}, headers=auth)
                ).status_code == 409
                assert (await api.post(path, json=takeover, headers=auth)).json()[
                    "session_epoch"
                ] == 2
                assert (await api.post(pulse_path, json=drain, headers=auth)).status_code == 409
                assert (await api.get(view)).json()["nodes"][0]["heartbeat_at"] is None
                assert await db.fetchval("SELECT count(*) FROM judge_nodes") == 1
                assert await db.fetchval("SELECT count(*) FROM judge_node_audit") == 3
                assert await db.fetchval("SELECT count(*) FROM judge_attempts") == 0

                # The API dependency still returns the earlier Principal. Revoke
                # the session while this write is actually waiting on its target.
                legacy = await api.post(
                    "/admin/judge-nodes", json={"display_name": "legacy", "max_concurrency": 1}
                )
                assert legacy.status_code == 201
                node = legacy.json()["node_id"]
                async with db.transaction():
                    await db.execute("SELECT FROM judge_nodes WHERE node_id=$1 FOR UPDATE", node)
                    rotate = asyncio.create_task(
                        api.post(f"/admin/judge-nodes/{node}/actions", json={"action": "rotate"})
                    )
                    async with asyncio.timeout(3):
                        while not await db.fetchval("""SELECT EXISTS(SELECT FROM pg_stat_activity
                            WHERE pg_backend_pid()=ANY(pg_blocking_pids(pid)))"""):
                            await asyncio.sleep(0)
                    await db.execute(
                        "UPDATE sessions SET revoked_at=clock_timestamp() WHERE token_hash=$1",
                        admin.session_token_hash,
                    )
                assert (await rotate).status_code == 403
                assert (
                    await api.post(
                        "/admin/judge-node-enrollments",
                        json={"template": {k: reg[k] for k in ("region", "tags", "capabilities")}},
                    )
                ).status_code == 403
                audit = (await api.get(f"/admin/judge-nodes/{node}/audit")).json()
                assert len(audit) == 1 and audit[0]["action"] == "legacy_create"
                assert audit[0]["request_id"] == legacy.headers["X-Request-ID"]
                assert audit[0]["actor_id"] == str(admin.account_id)
                assert (
                    await db.fetchval("SELECT token_hash FROM judge_nodes WHERE node_id=$1", node)
                    == hashlib.sha256(legacy.json()["node_token"].encode()).hexdigest()
                )
        finally:
            await db.close()
            await engine.dispose()

    asyncio.run(run())


def test_interactive_route_requires_two_helpers_cpu_quotas_and_combined_run_memory():
    import pytest

    from kf_oj.contracts.judge_control import NodeRegister
    from kf_oj.contracts.judging import MIB
    from kf_oj.contracts.judging_v2 import JobManifest
    from kf_oj.modules.submissions.cluster import _fits_idle

    root = FIXTURES.parents[2]
    policy = json.loads((root / "deploy/judge.admission.example.json").read_text())["multi_runtime"]
    policy["checker_modes"] = ["interactive"]
    reg = json.loads((FIXTURES / "judge-node-register.valid.json").read_text())
    cap = reg["capabilities"]
    cap.update(
        admission=policy,
        checker_modes=["interactive"],
        manifest_versions=[2],
        supported_languages=[c["language"] for c in policy["capabilities"]],
    )
    cap["resource_budget"]["cpu_millicores"] = 2000
    with pytest.raises(ValueError, match="two helpers"):
        NodeRegister.model_validate(reg)
    cap["factory_max_runs"] = 2
    cap["resource_budget"]["cpu_millicores"] = 1999
    with pytest.raises(ValueError, match="CPU quotas"):
        NodeRegister.model_validate(reg)
    cap["resource_budget"]["cpu_millicores"] = 2000
    node = NodeRegister.model_validate(reg).capabilities
    manifest = json.loads(
        (FIXTURES.parent / "contracts-v2/judge-manifest.valid-interactive.json").read_text()
    )
    # 256 MiB checker, 512 MiB single-stage ceiling. Compile stages never overlap.
    manifest["run_limits"]["memory_bytes"] = 256 * MIB + 1
    assert not _fits_idle(node, [], JobManifest.model_validate(manifest))
    manifest["run_limits"]["memory_bytes"] -= 1
    assert _fits_idle(node, [], JobManifest.model_validate(manifest))
    manifest["checker"]["toolchain"]["image_digest"] = "b" * 64
    assert not _fits_idle(node, [], JobManifest.model_validate(manifest))
