"""Exercise the actual ordered SQL projections on small, in-memory rows."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import DateTime, bindparam, create_engine, text

from kf_oj.modules.contests.models import ScheduledContest
from kf_oj.modules.contests.schedule import schedule_queries
from kf_oj.modules.identity.public import Principal
from kf_oj.modules.problems.models import Problem
from kf_oj.modules.problems.repository import catalog_query
from kf_oj.modules.submissions.public import catalog_progress


def test_running_contests_survive_future_schedule_and_paginate_ties():
    now = datetime(2026, 1, 1, tzinfo=UTC)
    with create_engine("sqlite://").begin() as db:
        db.exec_driver_sql(
            "CREATE TABLE scheduled_contests (key, title, starts_at, ends_at, "
            "format, participation_mode, is_rated)"
        )
        db.execute(
            text(
                "INSERT INTO scheduled_contests VALUES "
                "(:key, 'Cup', :start, :end, 'acm', 'team', 1)"
            ).bindparams(bindparam("start", type_=DateTime), bindparam("end", type_=DateTime)),
            [
                dict(key=str(i), start=now + timedelta(days=1), end=now + timedelta(days=2))
                for i in range(105)
            ]
            + [
                dict(key=key, start=now - timedelta(hours=1), end=now + timedelta(hours=1))
                for key in ("b", "a")
            ],
        )
        db.exec_driver_sql(
            "INSERT INTO scheduled_contests "
            "SELECT 'c', title, starts_at, ends_at, format, participation_mode, 0 "
            "FROM scheduled_contests WHERE key='a' UNION ALL "
            "SELECT 'd', 'League', starts_at, ends_at, format, participation_mode, 1 "
            "FROM scheduled_contests WHERE key='a' UNION ALL "
            "SELECT 'e', title, starts_at, ends_at, format, 'individual', 1 "
            "FROM scheduled_contests WHERE key='a'"
        )
        summary, page = schedule_queries(
            now,
            status="running",
            search="cup",
            format="acm",
            mode="team",
            rated=True,
            page=2,
            limit=1,
        )
        assert db.execute(summary).one() == (2, (now + timedelta(hours=1)).replace(tzinfo=None))
        assert db.scalars(page.with_only_columns(ScheduledContest.key)).all() == ["b"]


def test_catalog_filters_current_personal_progress_before_limit():
    # Admin visibility avoids PostgreSQL-only freeze arithmetic in this projection test.
    owner = Principal(uuid4(), "owner", role="admin")
    with create_engine("sqlite://").begin() as db:
        db.exec_driver_sql("CREATE TABLE problems (slug, active_version_id, enabled, visibility)")
        db.exec_driver_sql("CREATE TABLE problem_versions (id, published_at)")
        db.exec_driver_sql("CREATE TABLE problem_learning_metadata (problem_version_id)")
        db.exec_driver_sql("CREATE TABLE submissions (id, account_id)")
        db.exec_driver_sql(
            "CREATE TABLE evaluations (submission_id, problem_version_id, "
            "is_current, state, failure_code, final_report_digest, verdict)"
        )
        db.exec_driver_sql(
            "INSERT INTO problems VALUES ('a',1,1,'public'), ('b',2,1,'public'), ('c',3,1,'public')"
        )
        db.exec_driver_sql("INSERT INTO problem_versions VALUES (1,1),(2,1),(3,1)")
        db.execute(
            text("INSERT INTO submissions VALUES (1,:id),(2,:id),(3,'other')"),
            {"id": owner.account_id.hex},
        )
        db.exec_driver_sql(
            "INSERT INTO evaluations VALUES "
            "(1,2,1,'finished',NULL,'digest','wrong_answer'),"
            "(1,2,0,'finished',NULL,'digest','accepted'),"
            "(2,3,1,'finished',NULL,'digest','accepted'),"
            "(3,1,1,'finished',NULL,'digest','accepted')"
        )
        for status, slug in (("unsolved", "a"), ("attempted", "b"), ("solved", "c")):
            query = catalog_query(None, 1, progress=catalog_progress(owner), solve_status=status)
            assert db.scalars(query.with_only_columns(Problem.slug)).all() == [slug]
