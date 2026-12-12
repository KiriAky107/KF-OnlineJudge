"""Real PostgreSQL storage/authorization with explicitly synthetic grading records.

No fixture source is executed and no synthetic result is a real judge acceptance.
"""

import asyncio
import secrets
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import create_async_engine
from test_submission_create import setup_app

from kf_oj.contracts.learning import CreateTraining, LearningParameters, UpdateTrainingNote
from kf_oj.contracts.submissions import CreateSubmission
from kf_oj.modules.learning.public import IdempotencyConflict, LearningUnavailable
from kf_oj.modules.learning.service import LearningService
from kf_oj.modules.problems.learning_models import ProblemLearningMetadata
from kf_oj.modules.problems.models import ProblemVersion
from kf_oj.modules.submissions import public as records


def test_learning_endpoints_hide_contest_results_until_visible(postgres_url, tmp_path, monkeypatch):
    async def run():
        app, engine, module = await setup_app(postgres_url, tmp_path)
        monkeypatch.setattr(module, "build_engine", lambda _: engine)
        operator = create_async_engine(postgres_url)
        origin = "http://localhost:5173"
        try:
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app), base_url=origin, headers={"Origin": origin}
                ) as browser,
            ):
                password = secrets.token_urlsafe(24)
                actor = await app.state.identity.create_account("contest_learner", password)
                (
                    await browser.post(
                        "/api/v1/auth/login",
                        json={"username": actor.username, "password": password},
                    )
                ).raise_for_status()
                browser.headers["x-csrf-token"] = browser.cookies["kf_csrf"]
                version = await app.state.problems.import_directory(tmp_path / "import")
                plan = (
                    (
                        await browser.post(
                            "/api/v1/trainings", json={"count": 1, "idempotency_key": str(uuid4())}
                        )
                    )
                    .raise_for_status()
                    .json()
                )
                submissions = [
                    await app.state.submissions.create(
                        actor,
                        CreateSubmission(
                            problem_version_id=version,
                            language="c17",
                            idempotency_key=uuid4(),
                            source="Synthetic receipt fixture; no source is executed.",
                        ),
                    )
                    for _ in range(3)
                ]
                visible, oi, frozen = submissions
                async with operator.begin() as db:
                    await db.execute(
                        text("""
                        INSERT INTO scheduled_contests
                            (key, title, format, starts_at, ends_at, freeze_minutes)
                        VALUES
                            ('ongoing-oi', 'OI', 'oi', now() - interval '1 hour',
                             now() + interval '30 minutes', 0),
                            ('frozen-acm', 'ACM', 'acm', now() - interval '1 hour',
                             now() + interval '15 minutes', 30)
                    """)
                    )
                    await db.execute(
                        text("""
                            INSERT INTO contest_editor_problems (contest_key, version_id, position)
                            VALUES ('ongoing-oi', :version, 0), ('frozen-acm', :version, 0)
                        """),
                        {"version": version},
                    )
                    for submission in submissions:
                        await db.execute(
                            text(
                                "UPDATE evaluations SET state='finished', verdict=:verdict "
                                "WHERE id=:id"
                            ),
                            {
                                "verdict": "wrong_answer" if submission == visible else "accepted",
                                "id": submission.evaluation_id,
                            },
                        )

                # Simulate a plan persisted by the old learning projection.
                saved = (
                    (
                        await browser.post(
                            "/api/v1/trainings", json={"count": 1, "idempotency_key": str(uuid4())}
                        )
                    )
                    .raise_for_status()
                    .json()
                )
                assert saved["items"][0]["previously_accepted"] is True
                async with operator.begin() as db:
                    for submission, key in ((oi, "ongoing-oi"), (frozen, "frozen-acm")):
                        await db.execute(
                            text("UPDATE submissions SET contest_key=:key WHERE id=:id"),
                            {"key": key, "id": submission.submission_id},
                        )

                overview_path = "/api/v1/learning/overview"
                training_path = f"/api/v1/trainings/{plan['id']}"
                saved_path = f"/api/v1/trainings/{saved['id']}"
                overview = (await browser.get(overview_path)).raise_for_status().json()
                assert overview["verdict_counts"] == {"wrong_answer": 1}
                assert overview["accepted_version_ids"] == []
                assert [row["submission_id"] for row in overview["recent"]] == [
                    str(visible.submission_id)
                ]
                detail = (await browser.get(training_path)).raise_for_status().json()
                item = detail["items"][0]
                assert item["progress"] == "attempted"
                assert [row["submission_id"] for row in item["progress_evidence"]] == [
                    str(visible.submission_id)
                ]
                page = (await browser.get("/api/v1/trainings")).raise_for_status().json()
                assert page["items"][0]["completed_count"] == 0
                stale = (await browser.get(saved_path)).raise_for_status().json()["items"][0]
                assert stale["previously_accepted"] is False
                assert stale["timing"] is None and stale["reasons"] == []
                recommendations = (
                    (await browser.post("/api/v1/learning/recommendations", json={"count": 1}))
                    .raise_for_status()
                    .json()
                )
                assert recommendations["items"][0]["previously_accepted"] is False

                async with operator.begin() as db:
                    await db.execute(
                        text("""
                        UPDATE scheduled_contests SET ends_at=now() - interval '1 second'
                        WHERE key='ongoing-oi'
                    """)
                    )
                    await db.execute(
                        text("""
                        UPDATE scheduled_contests SET unfrozen_at=now() WHERE key='frozen-acm'
                    """)
                    )
                overview = (await browser.get(overview_path)).raise_for_status().json()
                assert overview["verdict_counts"] == {"wrong_answer": 1, "accepted": 2}
                assert overview["accepted_version_ids"] == [str(version)]
                detail = (await browser.get(training_path)).raise_for_status().json()
                assert detail["items"][0]["progress"] == "completed"
                restored = (await browser.get(saved_path)).raise_for_status().json()["items"][0]
                assert restored["previously_accepted"] is True
        finally:
            await operator.dispose()

    asyncio.run(run())


def test_problem_note_is_private_and_persistent(postgres_url, tmp_path, monkeypatch):
    async def run():
        app, engine, module = await setup_app(postgres_url, tmp_path)
        monkeypatch.setattr(module, "build_engine", lambda _: engine)
        operator = create_async_engine(postgres_url)
        origin = "http://localhost:5173"

        def client():
            return httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url=origin, headers={"Origin": origin}
            )

        async def login(browser, username):
            password = secrets.token_urlsafe(24)
            await app.state.identity.create_account(username, password)
            response = await browser.post(
                "/api/v1/auth/login", json={"username": username, "password": password}
            )
            assert response.status_code == 200
            browser.headers["x-csrf-token"] = browser.cookies["kf_csrf"]

        try:
            async with app.router.lifespan_context(app), client() as owner, client() as other:
                version = await app.state.problems.import_directory(tmp_path / "import")
                path = f"/api/v1/learning/problem-notes/{version}"
                notes_url = "/api/v1/learning/notes"
                empty = {"items": [], "next_after": None}
                assert (await owner.get(path)).status_code == 401
                assert (await owner.get(notes_url)).status_code == 401
                await login(owner, "problem_note_owner")
                await login(other, "problem_note_other")
                assert (await owner.get(notes_url)).json() == empty
                assert (await owner.get(path)).json() == {
                    "problem_version_id": str(version),
                    "note": "",
                    "updated_at": None,
                }
                draft = {"note": "## 边界\n\n注意 $l < r$。\n\n```cpp\nint l = 0;\n```"}
                denied = await owner.put(path, json=draft, headers={"x-csrf-token": ""})
                assert denied.status_code == 403
                assert (await owner.put(path, json={"note": "字" * 1001})).status_code == 422
                saved = await owner.put(path, json=draft)
                assert saved.status_code == 200 and saved.json()["note"] == draft["note"]
                assert saved.json()["updated_at"]
                assert (await owner.get(path)).json() == saved.json()
                assert (await other.get(path)).json()["note"] == ""
                own_other = await other.put(path, json={"note": "另一份笔记"})
                assert own_other.status_code == 200
                assert (await owner.get(path)).json() == saved.json()

                plan = await owner.post(
                    "/api/v1/trainings",
                    json={"idempotency_key": str(uuid4()), "count": 1, "title": "循环训练"},
                )
                assert plan.status_code == 201
                plan = plan.json()
                item_id = plan["items"][0]["id"]
                item_url = f"/api/v1/trainings/{plan['id']}/items/{item_id}"
                plans_url = "/api/v1/trainings"
                assert (await owner.get(plans_url)).json()["resume"] == {
                    "training_id": plan["id"],
                    "problem_version_id": str(version),
                }
                assert "resume" not in (await other.get(plans_url)).json()
                assert len((await owner.get(notes_url)).json()["items"]) == 1
                assert (
                    await owner.patch(item_url, json={"note": "复习循环不变量"})
                ).status_code == 200
                assert (await other.patch(item_url, json=draft)).status_code == 404

                first = await owner.get(notes_url, params={"search": "sYnThEtIc", "limit": 1})
                assert first.headers["Cache-Control"] == "no-store"
                assert first.json() == {
                    "items": [
                        {
                            "source": "problem",
                            "id": str(version),
                            "problem_version_id": str(version),
                            "problem_title": "Synthetic problem",
                            "problem_available": True,
                            "note": draft["note"],
                            "training_id": None,
                            "training_title": None,
                        }
                    ],
                    "next_after": f"problem:{version}",
                }
                second = await owner.get(
                    notes_url, params={"after": first.json()["next_after"], "limit": 1}
                )
                assert second.json() == {
                    "items": [
                        {
                            "source": "training",
                            "id": item_id,
                            "problem_version_id": str(version),
                            "problem_title": "Synthetic problem",
                            "problem_available": True,
                            "note": "复习循环不变量",
                            "training_id": plan["id"],
                            "training_title": "循环训练",
                        }
                    ],
                    "next_after": None,
                }
                assert [n["note"] for n in (await other.get(notes_url)).json()["items"]] == [
                    "另一份笔记"
                ]
                for term in ("%", "_", "复习循环不变量", "循环训练"):
                    assert (await owner.get(notes_url, params={"search": term})).json() == empty
                assert (await owner.get(notes_url, params={"search": "\x00"})).status_code == 422
                assert (await owner.get(notes_url, params={"after": "bad"})).status_code == 422

                new_version = await app.state.problems.import_directory(tmp_path / "import")
                assert new_version != version
                assert (await owner.get(notes_url)).json()["items"][0]["problem_version_id"] == str(
                    version
                )
                cleared = await owner.put(path, json={"note": ""})
                assert cleared.status_code == 200 and cleared.json()["updated_at"] is None
                assert (await owner.get(path)).json()["note"] == ""
                assert (await other.get(path)).json() == own_other.json()
                assert (await owner.get(notes_url)).json()["items"] == second.json()["items"]
                async with operator.begin() as db:
                    await db.execute(text("UPDATE problems SET enabled=false"))
                assert "resume" not in (await owner.get(plans_url)).json()
                training_note = (await owner.get(notes_url)).json()["items"][0]
                assert training_note["note"] == "复习循环不变量"
                assert training_note["training_id"] == plan["id"]
                assert not training_note["problem_available"]
                other_note = (await other.get(notes_url)).json()["items"][0]
                assert other_note["note"] == "另一份笔记" and not other_note["problem_available"]
                assert (await owner.put(path, json=draft)).status_code == 404
                archived_note = {"note": "下架后只修改我自己的笔记。"}
                assert (await other.put(path, json=archived_note)).status_code == 200
                assert (await other.get(notes_url)).json()["items"][0]["note"] == archived_note[
                    "note"
                ]
                assert (await other.put(path, json={"note": ""})).status_code == 200
                assert (await other.get(notes_url)).json() == empty
                assert (await other.put(path, json=archived_note)).status_code == 404
                assert (await owner.patch(item_url, json={"note": ""})).status_code == 200
                assert (await owner.get(notes_url)).json() == empty
                missing = "/api/v1/learning/problem-notes/" + str(uuid4())
                assert (await owner.put(missing, json=draft)).status_code == 404
                async with operator.connect() as db:
                    assert not await db.scalar(
                        text(
                            "SELECT has_table_privilege("
                            "'kf_oj_learning_worker', 'learning_problem_notes', 'SELECT')"
                        )
                    )
        finally:
            await operator.dispose()

    asyncio.run(run())


def test_real_plan_storage_scope_history_and_progress(postgres_url, tmp_path, monkeypatch):
    async def run():
        app, engine, mod = await setup_app(postgres_url, tmp_path)
        monkeypatch.setattr(mod, "build_engine", lambda _: engine)
        admin = create_async_engine(postgres_url)
        try:
            async with app.router.lifespan_context(app):
                # This fixture records more grades than the production submission budget.
                monkeypatch.setattr(app.state.submissions, "redis", None)
                a = await app.state.identity.create_account("learning_a", secrets.token_urlsafe(24))
                b = await app.state.identity.create_account("learning_b", secrets.token_urlsafe(24))
                old = await app.state.problems.import_directory(tmp_path / "import")

                async def submit(owner, version, verdict="accepted", days=0):
                    response = await app.state.submissions.create(
                        owner,
                        CreateSubmission(
                            problem_version_id=version,
                            language="c17",
                            idempotency_key=uuid4(),
                            source="synthetic learning storage fixture; never executed",
                        ),
                    )
                    async with admin.begin() as c:
                        await c.execute(
                            text("UPDATE evaluations SET state='finished',verdict=:v WHERE id=:id"),
                            {"v": verdict, "id": response.evaluation_id},
                        )
                        if days:
                            await c.execute(
                                text(
                                    "UPDATE submissions SET created_at=clock_timestamp()"
                                    "-:days * interval '1 day' WHERE id=:id"
                                ),
                                {"days": days, "id": response.submission_id},
                            )
                    return response

                await submit(a, old, days=120)
                version = await app.state.problems.import_directory(tmp_path / "import")
                async with app.state.sessions.begin() as s:
                    original = await s.get(ProblemVersion, version)
                    before = {
                        col.name: getattr(original, col.name)
                        for col in ProblemVersion.__table__.columns
                    }
                    s.add(
                        ProblemLearningMetadata(
                            problem_version_id=version, tags=["排序"], difficulty="easy", revision=1
                        )
                    )
                recommended = await app.state.learning.recommend(a, LearningParameters())
                assert recommended.items[0].problem_version_id == version
                assert not recommended.items[0].previously_accepted
                body = CreateTraining(idempotency_key=uuid4(), count=1)
                plans = await asyncio.gather(
                    *(app.state.learning.create(a, body) for _ in range(3))
                )
                plan = plans[0]
                assert len({p.id for p in plans}) == 1
                assert plan.items[0].progress == "not_started"
                with pytest.raises(IdempotencyConflict):
                    await app.state.learning.create(a, body.model_copy(update={"title": "changed"}))
                assert (await app.state.learning.page(b)).items == ()
                with pytest.raises(LearningUnavailable):
                    await app.state.learning.detail(b, plan.id)
                with pytest.raises(LearningUnavailable):
                    await app.state.learning.note(
                        b, plan.id, plan.items[0].id, UpdateTrainingNote(note="foreign")
                    )
                # Other account, earlier own AC, and older version do not complete this plan.
                await submit(b, version)
                await submit(a, version, days=1)
                await submit(a, old)
                assert (await app.state.learning.detail(a, plan.id)).completed_count == 0
                await submit(a, version, "wrong_answer")
                assert (await app.state.learning.detail(a, plan.id)).items[
                    0
                ].progress == "attempted"
                assert (await app.state.learning.page(a)).resume.problem_version_id == version
                ac = await submit(a, version)
                await submit(a, version, "wrong_answer")
                assert (await app.state.learning.detail(a, plan.id)).completed_count == 1
                assert (await app.state.learning.page(a)).resume is None

                recent_plans = []
                for number in range(49):
                    recent_plans.append(
                        await app.state.learning.create(
                            a,
                            CreateTraining(
                                idempotency_key=uuid4(), count=1, title=f"练习 {number}"
                            ),
                        )
                    )
                await submit(a, version, "wrong_answer")
                await submit(b, version)
                progress_queries = []

                def count_progress(_connection, _cursor, statement, *_):
                    query = statement.lower()
                    if "submissions" in query and "evaluations" in query:
                        progress_queries.append(statement)

                event.listen(engine.sync_engine, "before_cursor_execute", count_progress)
                try:
                    training_page = await app.state.learning.page(a)
                finally:
                    event.remove(engine.sync_engine, "before_cursor_execute", count_progress)
                assert len(training_page.items) == 50
                assert training_page.resume.training_id == recent_plans[-1].id
                assert training_page.resume.problem_version_id == version
                assert sum(row.completed_count for row in training_page.items) == 1
                assert training_page.items[-1].id == plan.id
                assert training_page.items[-1].completed_count == 1
                assert len(progress_queries) == 1

                updated = await app.state.learning.note(
                    a, plan.id, plan.items[0].id, UpdateTrainingNote(note="保留复习笔记")
                )
                assert updated.items[0].note == "保留复习笔记"
                async with app.state.sessions.begin() as s:
                    metadata = await s.get(ProblemLearningMetadata, version)
                    metadata.tags, metadata.difficulty, metadata.revision = ["图"], "hard", 2
                async with app.state.sessions() as s:
                    after = await s.get(ProblemVersion, version)
                    assert before == {
                        col.name: getattr(after, col.name)
                        for col in ProblemVersion.__table__.columns
                    }
                reread = await LearningService(app.state.sessions).detail(a, plan.id)
                assert reread.items[0].tags == ("排序",) and reread.items[0].metadata_revision == 1
                assert reread.items[0].note == "保留复习笔记"
                # Old plan + AC beyond overview window remain complete via separate query.
                async with admin.begin() as c:
                    await c.execute(
                        text(
                            "UPDATE learning_plans SET created_at=clock_timestamp()"
                            "-interval '150 days' WHERE id=:id"
                        ),
                        {"id": plan.id},
                    )
                    await c.execute(
                        text(
                            "UPDATE submissions SET created_at=clock_timestamp()"
                            "-interval '100 days' WHERE id=:id"
                        ),
                        {"id": ac.submission_id},
                    )
                    # 501 synthetic WA submissions truncate the overview; no judge attempts.
                    await c.execute(
                        text("""WITH inserted AS (
                        INSERT INTO submissions(id,account_id,problem_id,problem_version_id,
                            language,source_digest,idempotency_key,request_digest)
                        SELECT gen_random_uuid(),account_id,problem_id,problem_version_id,
                            language,source_digest,gen_random_uuid(),request_digest
                        FROM submissions CROSS JOIN generate_series(1,501) WHERE id=:sid
                        RETURNING id,problem_version_id
                    ) INSERT INTO evaluations(id,submission_id,problem_version_id,state,verdict)
                      SELECT gen_random_uuid(),id,problem_version_id,'finished','wrong_answer'
                      FROM inserted"""),
                        {"sid": ac.submission_id},
                    )
                overview = await app.state.learning.overview(a)
                assert overview.truncated and overview.submission_count == 500
                assert overview.accepted_version_ids == ()
                assert (
                    (await app.state.learning.recommend(a, LearningParameters()))
                    .items[0]
                    .previously_accepted
                )
                reread = await app.state.learning.detail(a, plan.id)
                assert reread.completed_count == 1
                assert any(
                    e.submission_id == ac.submission_id for e in reread.items[0].progress_evidence
                )
                async with app.state.sessions() as s:
                    progress = await records.learning_progress(
                        s, a, {version}, since=datetime.now(UTC) - timedelta(days=150)
                    )
                    assert progress[version].status == "completed"
                # A newer published version never silently replaces the stored plan reference.
                await app.state.problems.import_directory(tmp_path / "import")
                reread = await app.state.learning.detail(a, plan.id)
                assert reread.items[0].problem_version_id == version
                assert not reread.items[0].is_current_version
        finally:
            await admin.dispose()

    asyncio.run(run())
