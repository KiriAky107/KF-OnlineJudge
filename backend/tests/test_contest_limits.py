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


def test_contest_messages_enforce_roster_and_anonymous_public_replies():
    from sqlalchemy.orm import Session

    from kf_oj.contracts.contests import ContestAnnouncement, ContestQuestion, ContestReply
    from kf_oj.modules.contests import messages
    from kf_oj.modules.contests.models import ContestMessageRead, ContestMessageRow
    from kf_oj.modules.contests.schedule import ScheduleUnavailable
    from kf_oj.modules.identity.public import AdministrationDenied

    now = datetime.now(UTC)
    contest = ScheduledContest(
        key="cup", starts_at=now - timedelta(minutes=5), ends_at=now + timedelta(hours=1)
    )
    alice, bob, mate, visitor = [
        Principal(uuid4(), name) for name in ("alice", "bob", "mate", "visitor")
    ]
    admin = Principal(uuid4(), "admin", role="admin")
    team, problem = uuid4(), uuid4()
    roster = {
        p.account_id: ContestEntrant(
            contest_key="cup", account_id=p.account_id, team_id=team if p != bob else uuid4()
        )
        for p in (alice, bob, mate)
    }

    class Sessions(LocalSession):
        @asynccontextmanager
        async def begin(self):
            yield self

        async def require_active_session(self, db, principal):
            return principal.is_administrator

        async def require_administrator(self, db, principal):
            if not principal.is_administrator:
                raise AdministrationDenied

        async def get(self, model, key, **kwargs):
            if model is ScheduledContest:
                return contest
            if model is ContestEntrant:
                return roster.get(key[0])
            return key == ("cup", problem)

        def add(self, row):
            self.connection.add(row)
            # Retain aware timestamps across flushes (SQLite reloads them without UTC).
            self.connection.info.setdefault("messages", []).append(row)

        async def execute(self, query):
            return self.connection.execute(query)

    async def exercise():
        local = Sessions(session)
        service = ContestSchedules(local, local, None)

        async def post(actor, body, target=None):
            return await messages.post_message(service, actor, "cup", None, body, reply_to=target)

        async def read(actor):
            return await messages.inbox(
                service,
                actor,
                "cup",
                None,
                summary=False,
                page=0,
                version_id=None,
                status=None,
                author=None,
                since=None,
            )

        question = ContestQuestion(text="Question", version_id=problem)
        with pytest.raises(ContestAccessDenied):
            await post(visitor, question)
        with pytest.raises(ScheduleUnavailable):
            await post(alice, ContestQuestion(text="Other", version_id=uuid4()))
        private = await post(alice, question)
        reply = ContestReply(text="Answer", public=False)
        with pytest.raises(AdministrationDenied):
            await post(bob, reply, private)
        pending = await read(admin)
        assert pending.pending == 1 and pending.messages[0].author == alice.username
        await post(admin, reply, private)
        assert (await read(mate)).unread_replies == 1
        assert not (await read(bob)).messages
        public = await post(alice, ContestQuestion(text="General"))
        await post(admin, ContestReply(text="For everyone", public=True), public)
        await post(admin, ContestAnnouncement(text="Notice", pinned=True))
        feed = await read(bob)
        assert [m.text for m in feed.messages] == ["Notice", "General"]
        assert feed.messages[1].reply == "For everyone"
        assert all(m.author is None and m.team is None for m in feed.messages)
        await messages.mark_read(service, bob, "cup", None, feed.messages)
        assert (await read(bob)).unread_announcements == 0
        assert (await read(alice)).unread_announcements == 1
        await post(
            admin,
            ContestAnnouncement(text="Revision", edit_id=feed.messages[0].id, expected_revision=1),
        )
        await messages.mark_read(service, bob, "cup", None, feed.messages)
        assert (await read(bob)).unread_announcements == 1
        contest.allowed_ip_cidrs = ["192.0.2.0/24"]
        with pytest.raises(ContestAccessDenied, match="contest_ip_not_allowed"):
            await read(alice)
        contest.ends_at = now
        with pytest.raises(ContestAccessDenied, match="contest_not_running"):
            await post(alice, question)
        with pytest.raises(ContestAccessDenied):
            await read(visitor)

    with create_engine("sqlite://").begin() as connection, Session(connection) as session:
        connection.exec_driver_sql(
            "CREATE TABLE accounts (id,username,nickname,enabled,avatar_id,contest_temp_key)"
        )
        connection.exec_driver_sql("CREATE TABLE teams (id,name,description,team_rating)")
        connection.execute(
            text("INSERT INTO accounts (id,username) VALUES (:id,:name)"),
            {"id": alice.account_id.hex, "name": alice.username},
        )
        ContestMessageRow.__table__.create(connection)
        ContestMessageRead.__table__.create(connection)
        asyncio.run(exercise())
