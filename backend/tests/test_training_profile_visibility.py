"""Exercise profile privacy and training sharing with real storage and platform permissions."""

import asyncio
import secrets
from uuid import uuid4

import httpx
from conftest import connect, migrate
from test_problems import import_fixture
from test_submission_create import setup_app

from kf_oj.contracts.submissions import CreateSubmission

ORIGIN = "http://localhost:5173"
PUBLIC_PLANS = "/api/v1/learning/public-plans"
PRIVATE_PLANS = "/api/v1/trainings"


def browser(app):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url=ORIGIN, headers={"Origin": ORIGIN}
    )


async def login(app, client, username, nickname=None):
    password = secrets.token_urlsafe(24)
    actor = await app.state.identity.create_account(username, password, nickname=nickname)
    (
        await client.post("/api/v1/auth/login", json={"username": username, "password": password})
    ).raise_for_status()
    client.headers["x-csrf-token"] = client.cookies["kf_csrf"]
    return actor


def test_public_training_preview_and_private_clone(postgres_url, tmp_path, monkeypatch):
    async def run():
        app, engine, module = await setup_app(postgres_url, tmp_path)
        monkeypatch.setattr(module, "build_engine", lambda _: engine)
        async with (
            app.router.lifespan_context(app),
            browser(app) as owner,
            browser(app) as visitor,
            browser(app) as guest,
        ):
            await login(app, owner, "train_author", "Greedy Coach")
            await login(app, visitor, "train_visitor")
            await app.state.problems.import_directory(tmp_path / "import")
            extra = tmp_path / "second"
            import_fixture(extra, slug="second-exercise")
            await app.state.problems.import_directory(extra)

            created = (
                (
                    await owner.post(
                        PRIVATE_PLANS,
                        json={
                            "title": "Greedy practice",
                            "count": 2,
                            "idempotency_key": str(uuid4()),
                        },
                    )
                )
                .raise_for_status()
                .json()
            )
            plan_id = created["id"]
            private = f"{PRIVATE_PLANS}/{plan_id}"
            public = f"{PUBLIC_PLANS}/{plan_id}"
            visibility = f"/api/v1/learning/plans/{plan_id}/visibility"
            note_url = f"{private}/items/{created['items'][0]['id']}"
            (
                await owner.patch(note_url, json={"note": "The author's own notes"})
            ).raise_for_status()
            assert created["is_public"] is False
            assert (await visitor.patch(visibility, json={"is_public": True})).status_code == 404
            assert (await guest.get(public)).status_code == 404
            assert (await guest.get(PUBLIC_PLANS)).json()["items"] == []

            (await owner.patch(visibility, json={"is_public": True})).raise_for_status()
            for term in ("practice", "train_author", "greedy coach"):
                page = (await guest.get(PUBLIC_PLANS, params={"search": term, "limit": 1})).json()
                assert [item["id"] for item in page["items"]] == [plan_id]
                assert page["next_offset"] is None
            assert (await guest.get(PUBLIC_PLANS, params={"search": "%"})).json()["items"] == []
            # Republishing changes the slug target, never the snapshot or its clone.
            latest = await app.state.problems.import_directory(extra)
            old = next(
                item["problem_version_id"]
                for item in created["items"]
                if item["slug"] == "second-exercise"
            )
            assert (await guest.get(f"/api/v1/problems/versions/{old}")).json()[
                "is_active_version"
            ] is False
            current = (
                (await guest.get("/api/v1/problems/slug/second-exercise")).raise_for_status().json()
            )
            assert current["version_id"] == str(latest) and current["is_active_version"] is True
            preview = (await guest.get(public)).raise_for_status().json()
            assert preview["author_nickname"] == "Greedy Coach"
            assert preview["item_count"] == 2
            assert [item["version_id"] for item in preview["items"]] == [
                item["problem_version_id"] for item in created["items"]
            ]
            assert "note" not in preview["items"][0] and "evidence" not in preview["items"][0]
            assert (await guest.post(public + "/save")).status_code == 401

            copies = await asyncio.gather(*(visitor.post(public + "/save") for _ in range(2)))
            copy_id, retry_id = [copy.raise_for_status().json()["id"] for copy in copies]
            assert copy_id == retry_id and copy_id != plan_id
            clone = (await visitor.get(f"{PRIVATE_PLANS}/{copy_id}")).raise_for_status().json()
            assert clone["title"] == created["title"] and clone["is_public"] is False
            assert [item["problem_version_id"] for item in clone["items"]] == [
                item["problem_version_id"] for item in created["items"]
            ]
            assert all(not item["note"] and not item["evidence"] for item in clone["items"])
            assert (await owner.get(f"{PRIVATE_PLANS}/{copy_id}")).status_code == 404
            profile = (await guest.get("/api/v1/auth/users/train_author")).raise_for_status().json()
            assert [item["id"] for item in profile["public_trainings"]] == [plan_id]

            copy_visibility = f"/api/v1/learning/plans/{copy_id}/visibility"
            (await visitor.patch(copy_visibility, json={"is_public": True})).raise_for_status()
            first = (await guest.get(PUBLIC_PLANS, params={"limit": 1})).raise_for_status().json()
            assert first["items"][0]["id"] == copy_id and first["next_offset"] == 1
            second = (
                (await guest.get(PUBLIC_PLANS, params={"limit": 1, "offset": first["next_offset"]}))
                .raise_for_status()
                .json()
            )
            assert second["items"][0]["id"] == plan_id and second["next_offset"] is None

            (await owner.patch(visibility, json={"is_public": False})).raise_for_status()
            assert (await guest.get(public)).status_code == 404
            assert (await visitor.post(public + "/save")).status_code == 404
            assert (await visitor.get(f"{PRIVATE_PLANS}/{copy_id}")).status_code == 200

    asyncio.run(run())


def test_profile_section_privacy_hides_only_selected_sections(postgres_url, tmp_path, monkeypatch):
    async def run():
        app, engine, module = await setup_app(postgres_url, tmp_path)
        monkeypatch.setattr(module, "build_engine", lambda _: engine)
        async with (
            app.router.lifespan_context(app),
            browser(app) as owner,
            browser(app) as visitor,
            browser(app) as guest,
        ):
            actor = await login(app, owner, "profile_writer")
            await login(app, visitor, "profile_reader")
            version = await app.state.problems.import_directory(tmp_path / "import")
            (
                await owner.put(
                    f"/api/v1/learning/problem-notes/{version}",
                    json={"note": "Practice boundaries"},
                )
            ).raise_for_status()
            created = (
                (
                    await owner.post(
                        PRIVATE_PLANS, json={"count": 1, "idempotency_key": str(uuid4())}
                    )
                )
                .raise_for_status()
                .json()
            )
            plan_id, item_id = created["id"], created["items"][0]["id"]
            (
                await owner.patch(
                    f"{PRIVATE_PLANS}/{plan_id}/items/{item_id}", json={"note": "Private plan"}
                )
            ).raise_for_status()
            submission = await app.state.submissions.create(
                actor,
                CreateSubmission(
                    problem_version_id=version,
                    language="c17",
                    idempotency_key=uuid4(),
                    source="Synthetic receipt fixture; no source is executed.",
                ),
            )
            conn = await connect(postgres_url)
            try:
                await conn.execute(
                    "UPDATE evaluations SET state='finished', verdict='accepted', "
                    "final_report_digest=$1, final_report='{}' WHERE id=$2",
                    "a" * 64,
                    submission.evaluation_id,
                )
            finally:
                await conn.close()

            path = "/api/v1/auth/users/profile_writer"
            privacy = "/api/v1/auth/me/privacy"
            sections = {
                "public_notes": "notes",
                "public_submissions": "recent_submissions",
                "public_achievements": "achievements",
            }
            default = (await guest.get(path)).raise_for_status().json()
            assert default["public_notes"] is False and default["notes"] == []
            own = (await owner.get(path)).raise_for_status().json()
            assert [note["note"] for note in own["notes"]] == [
                "Practice boundaries",
                "Private plan",
            ]

            migrate(postgres_url, "downgrade", "0115_training_profile_visibility")
            conn = await connect(postgres_url)
            try:
                await conn.execute(
                    "UPDATE accounts SET public_notes = TRUE WHERE id=$1", actor.account_id
                )
            finally:
                await conn.close()
            migrate(postgres_url, "upgrade", "head")
            migrated = (await guest.get(path)).raise_for_status().json()
            assert migrated["public_notes"] is False and migrated["notes"] == []
            assert (await owner.get(path)).raise_for_status().json()["notes"] == own["notes"]

            (await owner.patch(privacy, json={"public_notes": True})).raise_for_status()
            opted_in = (await guest.get(path)).raise_for_status().json()
            assert [note["note"] for note in opted_in["notes"]] == ["Practice boundaries"]
            (
                await owner.patch(
                    f"/api/v1/learning/plans/{plan_id}/visibility", json={"is_public": True}
                )
            ).raise_for_status()
            public = (await guest.get(path)).raise_for_status().json()
            assert not public["is_owner"]
            assert [note["note"] for note in public["notes"]] == [
                "Practice boundaries",
                "Private plan",
            ]
            assert public["recent_submissions"][0]["id"] == str(submission.submission_id)
            assert public["achievements"] == [{"kind": "first_acceptance"}]
            closed = set()
            for flag in sections:
                settings = (
                    (await owner.patch(privacy, json={flag: False})).raise_for_status().json()
                )
                closed.add(flag)
                assert all(settings[k] is (k not in closed) for k in sections)
                response = (await visitor.get(path)).raise_for_status()
                assert "no-store" in response.headers["Cache-Control"]
                observed = response.json()
                assert observed["activity"] == public["activity"]
                assert observed["contest_rating"] == public["contest_rating"]
                for key, content in sections.items():
                    assert observed[key] is (key not in closed)
                    assert observed[content] == ([] if key in closed else public[content])

            own = (await owner.get(path)).raise_for_status().json()
            assert own["is_owner"]
            assert all(
                own[flag] is False and own[section] == public[section]
                for flag, section in sections.items()
            )
            (await owner.put(privacy, json={"profile_private": True})).raise_for_status()
            assert (await guest.get(path)).status_code == 403
            assert (await visitor.get(path)).status_code == 403
            assert (await owner.get(path)).raise_for_status().json() == own

    asyncio.run(run())


def test_owner_recent_solved_survives_more_than_a_page_of_failures(
    postgres_url, tmp_path, monkeypatch
):
    async def run():
        app, engine, module = await setup_app(postgres_url, tmp_path)
        monkeypatch.setattr(module, "build_engine", lambda _: engine)
        async with app.router.lifespan_context(app), browser(app) as owner, browser(app) as guest:
            actor = await login(app, owner, "recent_writer")
            version = await app.state.problems.import_directory(tmp_path / "import")
            created = await app.state.submissions.create(
                actor,
                CreateSubmission(
                    problem_version_id=version,
                    language="c17",
                    idempotency_key=uuid4(),
                    source="Synthetic fixture, never executed",
                ),
            )
            conn = await connect(postgres_url)
            try:
                await conn.execute(
                    """UPDATE evaluations SET state='finished', verdict='accepted',
                       final_report_digest=repeat('a',64), final_report='{}' WHERE id=$1""",
                    created.evaluation_id,
                )
                # A second AC with a different language, followed by 101 newer WAs.
                await conn.execute(
                    """WITH copies AS (
                        INSERT INTO submissions (id, account_id, problem_id, problem_version_id,
                            language, source_digest, idempotency_key, request_digest, created_at)
                        SELECT gen_random_uuid(), account_id, problem_id, problem_version_id,
                            'cpp20', source_digest, gen_random_uuid(), request_digest,
                            created_at + n * interval '1 microsecond'
                        FROM submissions CROSS JOIN generate_series(1,102) n WHERE id=$1
                        RETURNING id, problem_version_id, created_at
                    )
                    INSERT INTO evaluations (id, submission_id, problem_version_id, state,
                        verdict, final_report_digest, final_report)
                    SELECT gen_random_uuid(), id, problem_version_id, 'finished',
                        CASE WHEN row_number() OVER (ORDER BY created_at)=1
                            THEN 'accepted' ELSE 'wrong_answer' END, repeat('b',64), '{}'
                    FROM copies""",
                    created.submission_id,
                )
            finally:
                await conn.close()
            path = "/api/v1/auth/users/recent_writer"
            profile = (await owner.get(path)).raise_for_status().json()
            assert all(row["verdict"] == "wrong_answer" for row in profile["recent_submissions"])
            (solved,) = profile["recent_solved"]
            assert solved["problem_version_id"] == str(version) and solved["language"] == "cpp20"
            assert (await guest.get(path)).raise_for_status().json()["recent_solved"] == []
            status = f"/api/v1/submissions/problem-status/{version}"
            assert (await owner.get(status, params={"contest_key": "other"})).json() == {
                "solved": False,
                "latest": None,
            }

    asyncio.run(run())
