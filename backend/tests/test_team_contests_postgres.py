"""Exercise team contest registration and independent rating settlement on PostgreSQL."""

import asyncio
import secrets
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
from conftest import connect
from cryptography.fernet import Fernet
from test_maintenance_authority import set_administrator
from test_problems import import_fixture
from test_submission_create import setup_app

from kf_oj.modules.contests import captcha

ORIGIN = "http://localhost:5173"
KEY = "team-cup"
CONTEST = f"/api/v1/contests/{KEY}"
REGISTRATION = f"{CONTEST}/registration"


@asynccontextmanager
async def contest_clients(postgres_url, tmp_path, monkeypatch):
    monkeypatch.setenv("KF_OJ_BATCH_PASSWORD_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(captcha, "generate_code", lambda: "AB234")
    app, engine, module = await setup_app(postgres_url, tmp_path)
    monkeypatch.setattr(module, "build_engine", lambda _: engine)
    operator = await connect(postgres_url)
    try:
        async with app.router.lifespan_context(app), AsyncExitStack() as clients:

            async def login(name, *, admin=False):
                client = await clients.enter_async_context(
                    httpx.AsyncClient(
                        transport=httpx.ASGITransport(app),
                        base_url=ORIGIN,
                        headers={"Origin": ORIGIN},
                    )
                )
                password = secrets.token_urlsafe(24)
                account = await app.state.identity.create_account(name, password)
                if admin:
                    await set_administrator(operator, account.account_id, True)
                login = await client.post(
                    "/api/v1/auth/login", json={"username": name, "password": password}
                )
                client.headers["x-csrf-token"] = login.raise_for_status().json()["csrf_token"]
                return client, str(account.account_id)

            yield app, operator, login
    finally:
        await operator.close()


async def publish(admin, starts_at, ends_at, **settings):
    return await admin.post(
        "/api/v1/admin/contest-schedules",
        json={
            "key": KEY,
            "title": "Team Cup",
            "participation_mode": "team",
            "starts_at": starts_at.isoformat(),
            "ends_at": ends_at.isoformat(),
            **settings,
        },
    )


async def team(captain, name, *members):
    result = await captain.post(
        "/api/v1/teams",
        json={"name": name, "description": name, "idempotency_key": str(uuid4())},
    )
    team_id = result.raise_for_status().json()["id"]
    for client, account in members:
        (await client.put(f"/api/v1/teams/{team_id}/membership")).raise_for_status()
        response = await captain.put(
            f"/api/v1/teams/{team_id}/members/{account}", json={"decision": "approve"}
        )
        response.raise_for_status()
    return team_id


async def register(client, team_id, **fields):
    challenge = await client.post(f"{REGISTRATION}-captcha")
    return await client.put(
        REGISTRATION,
        json={
            "team_id": team_id,
            "captcha_id": challenge.raise_for_status().json()["captcha_id"],
            "captcha_code": "AB234",
        }
        | fields,
    )


def test_team_captain_registration_snapshots_all_members_and_locks_running_roster(
    postgres_url, tmp_path, monkeypatch
):
    async def run():
        async with contest_clients(postgres_url, tmp_path, monkeypatch) as (_, operator, login):
            admin, _ = await login("phase_admin", admin=True)
            captain, _ = await login("phase_captain")
            member, member_id = await login("phase_member")
            other, _ = await login("phase_other")
            applicant, applicant_id = await login("phase_applicant")
            first = await team(captain, "Alpha", (member, member_id))
            second = await team(other, "Beta", (member, member_id))
            now = datetime.now(UTC)
            starts, ends = now + timedelta(minutes=5), now + timedelta(hours=1)
            assert (await publish(admin, starts, ends, format="oi")).status_code == 422
            published = await publish(
                admin, starts, ends, registration_mode="password", password="team-pass"
            )
            assert published.raise_for_status().json()["max_team_size"] == 3

            assert (await register(member, first, password="team-pass")).status_code == 403
            assert (await register(captain, first, password="wrong")).status_code == 403
            assert (
                await register(captain, first, password="team-pass", captcha_code="WRONG")
            ).status_code == 422
            confirmed = (
                (await register(captain, first, password="team-pass")).raise_for_status().json()
            )
            assert confirmed["confirmed"] and confirmed["can_cancel"]
            roster = confirmed["team"]
            assert roster["id"] == first
            assert [account["username"] for account in roster["members"]] == [
                "phase_captain",
                "phase_member",
            ]
            status = (await member.get(REGISTRATION)).raise_for_status().json()
            assert status == {"confirmed": True, "can_cancel": False, "team": roster}
            overlap = await register(other, second, password="team-pass")
            assert (overlap.status_code, overlap.json()["detail"]) == (
                409,
                "contest_team_member_already_registered",
            )
            assert (await member.delete(REGISTRATION)).status_code == 403
            (await captain.delete(REGISTRATION)).raise_for_status()
            assert not (await member.get(REGISTRATION)).json()["confirmed"]
            (await register(captain, first, password="team-pass")).raise_for_status()

            path = f"/api/v1/teams/{first}"
            (await applicant.put(f"{path}/membership")).raise_for_status()
            await operator.execute(
                "UPDATE scheduled_contests SET starts_at=$1 WHERE key=$2",
                now - timedelta(minutes=1),
                KEY,
            )
            assert (await captain.delete(REGISTRATION)).status_code == 409
            blocked = (
                await member.delete(f"{path}/membership"),
                await captain.put(f"{path}/members/{member_id}", json={"decision": "remove"}),
                await captain.put(f"{path}/members/{applicant_id}", json={"decision": "approve"}),
            )
            assert all(
                response.status_code == 409
                and response.json()["detail"] == "contest_team_membership_locked"
                for response in blocked
            )
            await operator.execute(
                "UPDATE scheduled_contests SET ends_at=clock_timestamp() WHERE key=$1", KEY
            )
            (await member.delete(f"{path}/membership")).raise_for_status()
            assert (await member.get(REGISTRATION)).json()["team"] == roster

    asyncio.run(run())


def test_team_board_and_individual_performance_settle_independently(
    postgres_url, tmp_path, monkeypatch
):
    async def run():
        async with contest_clients(postgres_url, tmp_path, monkeypatch) as (app, operator, login):
            admin, _ = await login("phase_admin", admin=True)
            captain, captain_id = await login("phase_captain")
            member, member_id = await login("phase_member")
            other, other_id = await login("phase_other")
            bench, bench_id = await login("phase_bench")
            first = await team(captain, "Alpha", (member, member_id), (bench, bench_id))
            second = await team(other, "Beta")
            a = await app.state.problems.import_directory(tmp_path / "import")
            import_fixture(tmp_path / "second", slug="second-problem")
            b = await app.state.problems.import_directory(tmp_path / "second")
            now = datetime.now(UTC)
            start = now - timedelta(minutes=30)
            (
                await publish(
                    admin,
                    start,
                    now + timedelta(hours=1),
                    is_rated=True,
                    version_ids=[str(a), str(b)],
                )
            ).raise_for_status()
            (await register(captain, first)).raise_for_status()
            (await register(other, second)).raise_for_status()

            for client, account, team_id, problem, minute, verdict in (
                (captain, captain_id, first, a, 5, "wrong_answer"),
                (captain, captain_id, first, b, 9, "accepted"),
                (member, member_id, first, a, 10, "accepted"),
                (other, other_id, second, a, 12, "accepted"),
            ):
                submission = (
                    (
                        await client.post(
                            "/api/v1/submissions",
                            json={
                                "problem_version_id": str(problem),
                                "language": "c17",
                                "source": "synthetic receipt only",
                                "idempotency_key": str(uuid4()),
                                "contest_key": KEY,
                            },
                        )
                    )
                    .raise_for_status()
                    .json()
                )
                assert submission["team_id"] == team_id
                submitted_at = start + timedelta(minutes=minute)
                saved_by = await operator.fetchval(
                    "UPDATE submissions SET created_at=$1 WHERE id=$2 RETURNING account_id",
                    submitted_at,
                    UUID(submission["submission_id"]),
                )
                assert str(saved_by) == account
                await operator.execute(
                    "UPDATE evaluations SET state='finished', verdict=$1, updated_at=$2,"
                    "final_report_digest=$3, final_report='{}'::jsonb WHERE id=$4",
                    verdict,
                    submitted_at,
                    "a" * 64,
                    UUID(submission["evaluation_id"]),
                )

            snapshot = (await member.get(f"{CONTEST}/standings")).raise_for_status().json()
            alpha, beta = snapshot["rows"]
            assert (
                alpha["team"]["id"],
                alpha["rank"],
                alpha["solved"],
                alpha["penalty_minutes"],
            ) == (
                first,
                1,
                2,
                39,
            )
            assert alpha["cells"][0]["first_blood"] and alpha["cells"][0]["attempts"] == 2
            assert (beta["team"]["id"], beta["rank"], beta["solved"]) == (second, 2, 1)
            assert not beta["cells"][0]["first_blood"]

            await operator.execute(
                "UPDATE scheduled_contests SET ends_at=$1 WHERE key=$2", now, KEY
            )
            request = {"key": KEY, "title": "Team Cup", "ended_at": now.isoformat()}
            path = "/api/v1/admin/contest-settlements"
            settled = (await admin.post(path, json=request)).raise_for_status().json()
            assert settled["participants"] == 3 and settled["teams"] == 2
            assert (await admin.post(path, json=request)).json() == settled
            rankings = (
                (await admin.get("/api/v1/rankings/teams")).raise_for_status().json()["items"]
            )
            assert [
                (row["id"], row["team_rating"], row["contests"], row["solved"]) for row in rankings
            ] == [(first, 1565, 1, 2), (second, 1433, 1, 1)]
            assert [row["username"] for row in rankings[0]["members"]] == [
                "phase_captain",
                "phase_bench",
                "phase_member",
            ]
            for client, rank in ((captain, 1), (member, 2), (other, 3)):
                profile = (await client.get("/api/v1/contests/my-rating")).raise_for_status().json()
                assert profile["rated_contests"] == 1 and profile["history"][0]["rank"] == rank
            assert not (await bench.get("/api/v1/contests/my-rating")).json()["history"]

    asyncio.run(run())
