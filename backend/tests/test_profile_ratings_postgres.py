"""Exercise real aggregate and settlement data without running any submissions."""

import asyncio
import json
import secrets
from datetime import UTC, datetime, time, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from conftest import connect
from test_maintenance_authority import set_administrator
from test_problems import import_fixture
from test_submission_create import setup_app

from kf_oj.contracts.submissions import CreateSubmission
from kf_oj.modules.contests.rating import rating_deltas


def test_cf_style_delta_reference_cases():
    assert rating_deltas([1400, 1400], [1, 2]) == [65, -67]
    assert rating_deltas([1400, 1400, 1400], [1, 2, 2]) == [65, -34, -34]


def test_profile_activity_counts_verified_owned_problems_once(postgres_url, tmp_path, monkeypatch):
    async def run():
        app, engine, mod = await setup_app(postgres_url, tmp_path)
        monkeypatch.setattr(mod, "build_engine", lambda _: engine)
        async with app.router.lifespan_context(app):
            password = secrets.token_urlsafe(24)
            owner = await app.state.identity.create_account("profile_owner", password)
            other = await app.state.identity.create_account(
                "profile_other", secrets.token_urlsafe(24)
            )
            fixture = tmp_path / "import"
            old = await app.state.problems.import_directory(fixture)
            manifest = json.loads((fixture / "problem.json").read_text())
            (fixture / "problem.json").write_text(
                json.dumps(manifest | {"title": "Revised interval queries"})
            )
            current = await app.state.problems.import_directory(fixture)
            for slug in ("archived-notes", "outside-window"):
                import_fixture(tmp_path / slug, slug=slug)
            archived = await app.state.problems.import_directory(tmp_path / "archived-notes")
            historical = await app.state.problems.import_directory(tmp_path / "outside-window")

            async def create(actor, version_id):
                return await app.state.submissions.create(
                    actor,
                    CreateSubmission(
                        problem_version_id=version_id,
                        language="c17",
                        idempotency_key=uuid4(),
                        source="synthetic profile receipt; never executed",
                    ),
                )

            owner_rows = [
                await create(owner, key) for key in (old, current, old, archived, historical)
            ]
            foreign = await create(other, historical)
            now = datetime.now(UTC)
            fixture_rows = [
                (owner_rows[0], now - timedelta(days=20), "a" * 64),
                (owner_rows[1], now - timedelta(days=10), "b" * 64),
                (owner_rows[2], now - timedelta(days=1), None),
                (owner_rows[3], now - timedelta(days=2), "c" * 64),
                (owner_rows[4], now - timedelta(days=365), "d" * 64),
                (foreign, now - timedelta(days=1), "e" * 64),
            ]
            conn = await connect(postgres_url)
            try:
                async with conn.transaction():
                    for submission, submitted_at, digest in fixture_rows:
                        await conn.execute(
                            "UPDATE submissions SET created_at=$1 WHERE id=$2",
                            submitted_at,
                            submission.submission_id,
                        )
                        await conn.execute(
                            "UPDATE evaluations SET state='finished', verdict='accepted',"
                            "updated_at=$1, final_report_digest=$2, final_report=$3::jsonb "
                            "WHERE id=$4",
                            submitted_at,
                            digest,
                            "{}" if digest is not None else None,
                            submission.evaluation_id,
                        )
                    await conn.executemany(
                        "INSERT INTO problem_learning_metadata"
                        "(problem_version_id, tags, difficulty, revision) VALUES ($1,'[]',$2,1)",
                        [(old, "easy"), (current, "hard"), (historical, "medium")],
                    )
                    await conn.execute(
                        "UPDATE problem_learning_metadata SET difficulty_key='luogu_provincial' "
                        "WHERE problem_version_id=$1",
                        current,
                    )
                    await conn.execute(
                        "UPDATE problems SET enabled=false WHERE slug='archived-notes'"
                    )
            finally:
                await conn.close()

            origin = "http://localhost:8000"
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=origin, headers={"Origin": origin}
            ) as client:
                (
                    await client.post(
                        "/api/v1/auth/login",
                        json={"username": owner.username, "password": password},
                    )
                ).raise_for_status()
                activity = (
                    (await client.get("/api/v1/submissions/activity")).raise_for_status().json()
                )
                assert sum(day["count"] for day in activity["days"]) == 4
                assert activity["solved_by_difficulty"] == dict(easy=0, medium=0, hard=1, unrated=1)
                assert activity["solved_by_difficulty_key"] == {"luogu_provincial": 1}
                assert activity["oi_score"] is None
                profile_path = f"/api/v1/auth/users/{owner.username}"
                assert (await client.get(profile_path)).raise_for_status().json()[
                    "activity"
                ] == activity
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url=origin
                ) as guest:
                    public_activity = (
                        (await guest.get(profile_path)).raise_for_status().json()["activity"]
                    )
                    assert sum(day["count"] for day in public_activity["days"]) == 3
                    assert public_activity["solved_by_difficulty"] == dict(
                        easy=0, medium=0, hard=1, unrated=0
                    )
                    assert public_activity["solved_by_difficulty_key"] == {"luogu_provincial": 1}

                history = "/api/v1/submissions"
                ordinary = (
                    (await client.get(history, params={"limit": 4})).raise_for_status().json()
                )
                assert "problem_versions" not in ordinary
                identified = (
                    (
                        await client.get(
                            history, params={"limit": 4, "include_problem_versions": True}
                        )
                    )
                    .raise_for_status()
                    .json()
                )
                assert identified["items"] == ordinary["items"]
                assert identified["problem_versions"] == {
                    str(current): {"title": "Revised interval queries", "available": True},
                    str(old): {"title": "Synthetic problem", "available": True},
                    str(archived): {"title": "Synthetic problem", "available": False},
                }

    asyncio.run(run())


def test_owner_activity_final_standings_and_custom_difficulty(postgres_url, tmp_path, monkeypatch):
    async def run():
        app, engine, mod = await setup_app(postgres_url, tmp_path)
        monkeypatch.setattr(mod, "build_engine", lambda _: engine)
        async with app.router.lifespan_context(app):
            passwords = {name: secrets.token_urlsafe(24) for name in ("work_admin", "work_member")}
            accounts = {
                name: await app.state.identity.create_account(name, password)
                for name, password in passwords.items()
            }
            zone = ZoneInfo("Asia/Shanghai")
            midnight = datetime.combine(
                datetime.now(zone).date() - timedelta(days=1), time.min, zone
            )
            version = await app.state.problems.import_directory(tmp_path / "import")
            created = [
                await app.state.submissions.create(
                    accounts[name],
                    CreateSubmission(
                        problem_version_id=version,
                        language="c17",
                        idempotency_key=uuid4(),
                        source="fixture only",
                    ),
                )
                for name in ("work_admin", "work_admin", "work_member", "work_admin")
            ]
            conn = await connect(postgres_url)
            try:
                await set_administrator(conn, accounts["work_admin"].account_id, True)
                await conn.executemany(
                    "UPDATE submissions SET created_at=$1 WHERE id=$2",
                    list(
                        zip(
                            (
                                midnight - timedelta(seconds=1),
                                midnight,
                                midnight,
                                midnight - timedelta(days=366),
                            ),
                            (item.submission_id for item in created),
                            strict=True,
                        )
                    ),
                )
            finally:
                await conn.close()
            origin = "http://localhost:8000"
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=origin
            ) as client:
                activity_path = "/api/v1/submissions/activity"
                assert (await client.get(activity_path)).status_code == 401

                async def login(name):
                    response = await client.post(
                        "/api/v1/auth/login",
                        json={"username": name, "password": passwords[name]},
                        headers={"Origin": origin},
                    )
                    assert response.status_code == 200
                    return {"Origin": origin, "X-CSRF-Token": response.json()["csrf_token"]}

                now = datetime.now(UTC)
                contest = {
                    "key": "round-one",
                    "title": "第一场正式赛",
                    "ended_at": (now - timedelta(hours=2)).isoformat(),
                    "standings": [
                        {"username": "work_admin", "rank": 1},
                        {"username": "work_member", "rank": 2},
                    ],
                }
                settlement = "/api/v1/admin/contest-settlements"
                rating = "/api/v1/contests/my-rating"
                difficulties = "/api/v1/problems/difficulty-levels"
                custom = "/api/v1/admin/problem-difficulty-levels/beginner_plus"
                level = {"label": "进阶入门", "score": 1050, "color": "#36aa80", "tier": "easy"}
                headers = await login("work_member")
                assert (
                    await client.post(settlement, json=contest, headers=headers)
                ).status_code == 403
                assert (await client.put(custom, json=level, headers=headers)).status_code == 403
                assert (await client.get(rating)).json()["rating"] is None
                response = await client.get(activity_path)
                assert response.headers["Cache-Control"] == "no-store"
                assert response.json()["days"] == [{"day": midnight.date().isoformat(), "count": 1}]

                headers = await login("work_admin")
                response = await client.get(activity_path)
                assert response.json()["days"] == [
                    {"day": (midnight.date() - timedelta(days=1)).isoformat(), "count": 1},
                    {"day": midnight.date().isoformat(), "count": 1},
                ]
                assert response.json()["time_zone"] == "Asia/Shanghai"

                response = await client.post(settlement, json=contest, headers=headers)
                assert response.status_code == 200, response.text
                retry = await client.post(
                    settlement,
                    json=contest | {"standings": list(reversed(contest["standings"]))},
                    headers=headers,
                )
                assert retry.json() == response.json()
                changed = await client.post(
                    settlement, json=contest | {"title": "different"}, headers=headers
                )
                assert changed.status_code == 409
                own_rating = (await client.get(rating)).json()
                assert own_rating["rating"] == own_rating["highest_rating"] == 565
                assert own_rating["rated_contests"] == 1 and own_rating["history"][0]["rank"] == 1

                metadata = f"/api/v1/admin/problem-versions/{version}/learning-metadata"
                assert (await client.get(difficulties)).json()[0]["key"] == "easy"
                response = await client.put(custom, json=level, headers=headers)
                assert response.status_code == 200, response.text
                assert (
                    await client.put(custom, json=level | {"tier": "hard"}, headers=headers)
                ).status_code == 422
                response = await client.put(
                    metadata,
                    headers=headers,
                    json={
                        "tags": ["数组"],
                        "difficulty": "easy",
                        "difficulty_key": "beginner_plus",
                    },
                )
                assert response.status_code == 200, response.text
                assert response.json()["difficulty_key"] == "beginner_plus"
                response = await client.get(f"/api/v1/problems/versions/{version}")
                assert response.json()["difficulty_level"] == level | {"key": "beginner_plus"}
                page = await client.get(
                    "/api/v1/problems", params={"difficulty_key": "beginner_plus"}
                )
                assert [item["version_id"] for item in page.json()["items"]] == [str(version)]
                assert (
                    await client.get("/api/v1/problems", params={"difficulty_key": "easy"})
                ).json()["items"] == []
                assert (await client.get("/api/v1/problems", params={"difficulty": "easy"})).json()[
                    "items"
                ]
                next_contest = {
                    "key": "round-two",
                    "title": "第二场正式赛",
                    "ended_at": (now - timedelta(hours=1)).isoformat(),
                    "standings": [
                        {"username": "work_admin", "rank": 2},
                        {"username": "work_member", "rank": 1},
                    ],
                }
                response = await client.post(settlement, json=next_contest, headers=headers)
                assert response.status_code == 200, response.text
                conflict = await client.post(
                    settlement, json=contest | {"key": "older-round"}, headers=headers
                )
                assert conflict.status_code == 409
                next_rating = (await client.get(rating)).json()
                assert next_rating["rated_contests"] == 2 and next_rating["rating"] == 839
                assert next_rating["history"][0]["old_rating"] == 565
                member_headers = await login("work_member")
                other = (await client.get(rating)).json()
                assert other["rating"] == 858 and other["history"][0]["rank"] == 1
                assert other["history"][0]["old_rating"] == 433
                public = (
                    (await client.get("/api/v1/auth/users/work_admin")).raise_for_status().json()
                )
                assert not public["is_owner"] and public["contest_rating"] == next_rating
                conn = await connect(postgres_url)
                try:
                    await conn.execute(
                        "INSERT INTO scheduled_contests "
                        "(key, title, starts_at, ends_at, public_standings) "
                        "SELECT key, title, ended_at - interval '1 hour', ended_at, false "
                        "FROM rated_contests WHERE key='round-two'"
                    )
                finally:
                    await conn.close()
                public = (
                    (await client.get("/api/v1/auth/users/work_admin")).raise_for_status().json()
                )
                assert public["contest_rating"] == next_rating | {
                    "history": next_rating["history"][1:]
                }
                (
                    await client.put(
                        "/api/v1/auth/me/privacy",
                        json={"profile_private": True},
                        headers=member_headers,
                    )
                ).raise_for_status()
                await login("work_admin")
                assert (await client.get(rating)).raise_for_status().json() == next_rating
                assert (await client.get("/api/v1/auth/users/work_member")).status_code == 403

    asyncio.run(run())
