"""Use the platform database role to check public discussion history and visibility."""

import asyncio
import secrets
from uuid import uuid4

import httpx
from conftest import connect
from test_maintenance_authority import set_administrator
from test_submission_create import setup_app


def test_discussion_retries_revisions_and_visibility(postgres_url, tmp_path, monkeypatch):
    async def exercise():
        app, engine, module = await setup_app(postgres_url, tmp_path)
        monkeypatch.setattr(module, "build_engine", lambda _: engine)
        database = await connect(postgres_url)
        origin = "http://localhost:5173"

        def browser():
            return httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url=origin, headers={"origin": origin}
            )

        async def login(client, name, *, admin=False):
            password = secrets.token_urlsafe(24)
            account = await app.state.identity.create_account(name, password)
            if admin:
                await set_administrator(database, account.account_id, True)
            response = await client.post(
                "/api/v1/auth/login", json={"username": name, "password": password}
            )
            assert response.status_code == 200, response.text
            client.headers["x-csrf-token"] = client.cookies["kf_csrf"]

        base = "/api/v1/discussions"
        try:
            async with (
                app.router.lifespan_context(app),
                browser() as owner,
                browser() as other,
                browser() as public,
            ):
                await login(owner, "forum_writer")
                await login(other, "forum_reader", admin=True)
                version = await app.state.problems.import_directory(tmp_path / "import")
                post = {
                    "kind": "solution",
                    "title": "Counting pairs",
                    "body": "Keep a frequency table.",
                    "problem_version_id": str(version),
                    "idempotency_key": str(uuid4()),
                }
                assert (await public.post(base, json=post)).status_code == 401
                first, replay = await asyncio.gather(
                    owner.post(base, json=post), owner.post(base, json=post)
                )
                assert first.status_code == replay.status_code == 201, first.text
                assert first.json()["id"] == replay.json()["id"]
                post_id = first.json()["id"]
                detail = f"{base}/{post_id}"
                comments = f"{detail}/comments"
                changed = {
                    "title": post["title"],
                    "body": "Count each ordered pair.",
                    "revision": 1,
                }
                assert (await other.put(detail, json=changed)).status_code == 403
                assert (await owner.put(detail, json=changed)).json()["revision"] == 2
                archived = await database.fetchval(
                    "SELECT body FROM community_post_revisions WHERE entry_id=$1::text::uuid "
                    "AND revision=1",
                    post_id,
                )
                assert archived == post["body"]
                stale = changed | {"body": "An edit from an older tab."}
                assert (await owner.put(detail, json=stale)).status_code == 409
                assert (
                    await owner.post(base, json=post | {"body": "Different"})
                ).status_code == 409
                assert (await public.get(detail)).json()["body"] == changed["body"]

                comment = {"idempotency_key": str(uuid4()), "body": "Does order matter?"}
                response = await other.post(comments, json=comment)
                assert response.status_code == 201, response.text
                comment_id = response.json()["id"]
                assert (await other.post(comments, json=comment)).json()["id"] == comment_id
                assert (await public.get(detail)).json()["comment_count"] == 1
                assert [c["id"] for c in (await public.get(comments)).json()["items"]] == [
                    comment_id
                ]
                assert (await owner.delete(detail)).status_code == 403

                await database.execute(
                    "UPDATE problems SET enabled = false WHERE active_version_id=$1", version
                )
                assert (await public.get(base)).json()["items"] == []
                assert (await public.get(detail)).status_code == 404
                assert (await public.get(comments)).status_code == 404
                assert (await other.post(comments, json=comment)).status_code == 404
                await database.execute(
                    "UPDATE problems SET enabled = true WHERE active_version_id=$1", version
                )
                assert (await other.delete(f"{comments}/{comment_id}")).status_code == 204
                assert (await public.get(detail)).json()["comment_count"] == 0
                assert (await public.get(comments)).json()["items"] == []
                assert (await other.delete(detail)).status_code == 204
                assert (await public.get(detail)).status_code == 404
        finally:
            await database.close()
            await engine.dispose()

    asyncio.run(exercise())
