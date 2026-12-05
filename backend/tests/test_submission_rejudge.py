"""Check rejudge history and outbox admission with the real platform database role."""

import asyncio
import secrets
from uuid import uuid4

import httpx
from conftest import connect
from test_maintenance_authority import set_administrator
from test_submission_create import setup_app


def test_rejudge_keeps_original_and_admits_one_new_evaluation(postgres_url, tmp_path, monkeypatch):
    async def exercise():
        app, engine, module = await setup_app(postgres_url, tmp_path)
        monkeypatch.setattr(module, "build_engine", lambda _: engine)
        database = await connect(postgres_url)
        origin = "http://localhost:5173"

        def browser():
            return httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url=origin, headers={"origin": origin}
            )

        async def login(client, username, *, admin=False):
            password = secrets.token_urlsafe(24)
            account = await app.state.identity.create_account(username, password)
            if admin:
                await set_administrator(database, account.account_id, True)
            response = await client.post(
                "/api/v1/auth/login", json={"username": username, "password": password}
            )
            assert response.status_code == 200, response.text
            client.headers["x-csrf-token"] = client.cookies["kf_csrf"]
            return account.account_id

        try:
            async with (
                app.router.lifespan_context(app),
                browser() as owner,
                browser() as operator,
            ):
                await login(owner, "rejudge_owner")
                actor = await login(operator, "rejudge_operator", admin=True)
                version = await app.state.problems.import_directory(tmp_path / "import")
                submission = {
                    "problem_version_id": str(version),
                    "language": "c17",
                    "idempotency_key": str(uuid4()),
                    "source": "synthetic source, never executed",
                }
                created = await owner.post("/api/v1/submissions", json=submission)
                assert created.status_code == 201, created.text
                sid = created.json()["submission_id"]
                original = created.json()["evaluation_id"]
                detail = f"/api/v1/submissions/{sid}"
                endpoint = f"/api/v1/admin/submissions/{sid}/rejudge"
                body = {"operation_id": str(uuid4())}
                assert (await owner.post(endpoint, json=body)).status_code == 403
                assert (await operator.post(endpoint, json=body)).status_code == 409

                async with database.transaction():
                    await database.execute("SET LOCAL ROLE kf_oj_coordinator")
                    await database.execute(
                        "UPDATE evaluations SET state='finished',verdict='wrong_answer' "
                        "WHERE id=$1::text::uuid",
                        original,
                    )

                response, replay = await asyncio.gather(
                    operator.post(endpoint, json=body), operator.post(endpoint, json=body)
                )
                assert response.status_code == replay.status_code == 202, response.text
                current = response.json()["evaluation_id"]
                assert current != original and replay.json() == response.json()
                assert response.json()["problem_version_id"] == str(version)
                assert (
                    await operator.post(endpoint, json={"operation_id": str(uuid4())})
                ).status_code == 409

                latest = await owner.get(detail)
                archived = await owner.get(detail, params={"evaluation_id": original})
                assert (latest.json()["evaluation_id"], latest.json()["state"]) == (
                    current,
                    "queued",
                )
                assert (archived.json()["evaluation_id"], archived.json()["verdict"]) == (
                    original,
                    "wrong_answer",
                )
                first = (await owner.get(detail + "/evaluations", params={"limit": 1})).json()
                assert first["items"][0]["evaluation_id"] == current
                assert first["items"][0]["is_current"] is True
                second = (
                    await owner.get(
                        detail + "/evaluations", params={"limit": 1, "after": first["next_after"]}
                    )
                ).json()
                assert second["items"][0]["evaluation_id"] == original
                assert second["items"][0]["is_current"] is False
                assert second["next_after"] is None
                admin_history = await operator.get(detail + "/evaluations")
                assert admin_history.status_code == 200
                assert [row["evaluation_id"] for row in admin_history.json()["items"]] == [
                    current,
                    original,
                ]
                admin_archive = await operator.get(detail, params={"evaluation_id": original})
                assert admin_archive.status_code == 200
                assert admin_archive.json()["owned"] is False
                assert admin_archive.json()["evaluation_id"] == original
                retry = await owner.post("/api/v1/submissions", json=submission)
                assert retry.json()["evaluation_id"] == original
                assert len((await owner.get("/api/v1/submissions")).json()["items"]) == 1
                entry = await database.fetchrow(
                    "SELECT e.rejudge_actor_id, e.problem_version_id, o.evaluation_id "
                    "FROM evaluations e JOIN outbox o ON o.evaluation_id=e.id "
                    "WHERE e.rejudge_operation_id=$1::text::uuid",
                    body["operation_id"],
                )
                assert entry and tuple(map(str, entry.values())) == (
                    str(actor),
                    str(version),
                    current,
                )
                assert await database.fetchval("SELECT count(*) FROM outbox") == 2
        finally:
            await database.close()

    asyncio.run(exercise())
