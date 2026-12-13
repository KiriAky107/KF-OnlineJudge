"""Exercise contest policies with local SQL and no external services."""

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from kf_oj.modules.contests.models import ContestEditorProblem, ContestEntrant, ScheduledContest
from kf_oj.modules.contests.public import ContestAccessDenied
from kf_oj.modules.contests.schedule import ContestSchedules, ScheduleConflict, require_capacity
from kf_oj.modules.identity.public import Principal
from kf_oj.modules.problems.public import ProblemUnavailable, statement_image


class LocalSession:
    def __init__(self, connection):
        self.connection = connection

    async def scalar(self, query):
        return self.connection.scalar(query)


def test_rated_capacity_counts_registrations_and_whole_batches():
    with create_engine("sqlite://").begin() as connection:
        db = LocalSession(connection)
        contest = ScheduledContest(key="cup", is_rated=True, participation_mode="individual")
        connection.exec_driver_sql("CREATE TABLE contest_entrants (contest_key)")
        connection.exec_driver_sql("CREATE TABLE contest_team_registrations (contest_key)")
        connection.execute(
            text("INSERT INTO contest_entrants VALUES (:key)"), [{"key": "cup"}] * 511
        )
        asyncio.run(require_capacity(db, contest, 1))
        with pytest.raises(ScheduleConflict, match="rated_capacity"):
            asyncio.run(require_capacity(db, contest, 2))
        connection.exec_driver_sql("INSERT INTO contest_entrants VALUES ('cup'), ('cup')")
        contest.is_rated = False
        asyncio.run(require_capacity(db, contest, 1))
        with pytest.raises(ScheduleConflict, match="rated_capacity"):
            asyncio.run(require_capacity(db, contest, 0, enabling=True))
        contest.is_rated = True
        contest.participation_mode = "team"
        asyncio.run(require_capacity(db, contest, 1))
        connection.execute(
            text("INSERT INTO contest_team_registrations VALUES (:key)"), [{"key": "cup"}] * 512
        )
        with pytest.raises(ScheduleConflict, match="rated_capacity"):
            asyncio.run(require_capacity(db, contest, 1))


def test_statement_images_follow_contest_access_with_discussions_disabled():
    now = datetime.now(UTC)
    version = uuid4()
    entrant = Principal(uuid4(), "entrant")
    contest = ScheduledContest(
        key="cup",
        starts_at=now - timedelta(hours=1),
        ends_at=now + timedelta(hours=1),
        discussion_disabled=True,
    )
    digest, legacy, unrelated = "a" * 64, "b" * 64, "c" * 64

    class Sessions(LocalSession):
        @asynccontextmanager
        async def begin(self):
            yield self

        async def require_active_session(self, db, principal):
            return True

        async def get(self, model, key, **kwargs):
            return {
                (ScheduledContest, "cup"): contest,
                (ContestEditorProblem, ("cup", version)): True,
                (ContestEntrant, (entrant.account_id, "cup")): True,
            }.get((model, key))

    with create_engine("sqlite://").begin() as connection:
        db = Sessions(connection)
        schedules = ContestSchedules(db, db, None)
        connection.exec_driver_sql("CREATE TABLE problems (id, enabled, visibility)")
        connection.exec_driver_sql("INSERT INTO problems VALUES (1,1,'contest_only')")
        connection.exec_driver_sql(
            "CREATE TABLE problem_versions (id,problem_id,published_at,statement)"
        )
        source = (
            f"![new](/api/v1/admin/statement-images/{digest}) "
            f"![old](/api/v1/discussions/images/{legacy})"
        )
        connection.exec_driver_sql(
            "INSERT INTO problem_versions VALUES (?,1,1,?)", (version.hex, source)
        )
        for table, value in (("statement_images", digest), ("community_images", legacy)):
            connection.exec_driver_sql(f"CREATE TABLE {table} (digest,data)")
            connection.exec_driver_sql(
                f"INSERT INTO {table} VALUES (?,?), (?,?)", (value, b"picture", unrelated, b"other")
            )

        def read(value, viewer=entrant):
            return asyncio.run(
                schedules.problem_detail(viewer, "cup", version, None, image_digest=value)
            )

        assert read(digest) == read(legacy) == b"picture"
        with pytest.raises(ProblemUnavailable):
            read(unrelated)
        with pytest.raises(ProblemUnavailable):
            asyncio.run(statement_image(db, version, digest))
        with pytest.raises(ContestAccessDenied):
            read(digest, Principal(uuid4(), "other"))
