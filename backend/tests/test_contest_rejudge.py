"""Official ratings and rejudging share one boundary. No user program is executed."""

import asyncio
import secrets
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from conftest import connect, ready_consumer
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_contest_limits import LocalSession
from test_maintenance_authority import set_administrator
from test_problems import import_fixture, platform_role

from kf_oj.contracts.contests import SettleContest
from kf_oj.contracts.problem_maintenance import ReviseProblem
from kf_oj.contracts.rejudge import CreateRejudgeJob, RejudgeFilters
from kf_oj.contracts.submissions import CreateSubmission, QueueSubmissionRejudge
from kf_oj.infra.artifacts.repository import ArtifactRepository
from kf_oj.infra.artifacts.store import ArtifactStore
from kf_oj.modules.contests.models import ScheduledContest
from kf_oj.modules.contests.service import ContestRatings, SettlementConflict
from kf_oj.modules.contests.standings import Board
from kf_oj.modules.identity.service import IdentityService
from kf_oj.modules.operations.service import MaintenanceAudit
from kf_oj.modules.problems.maintenance import ProblemMaintenance
from kf_oj.modules.problems.service import ProblemService
from kf_oj.modules.submissions.public import RejudgeConflict, contest_settlement_blocker
from kf_oj.modules.submissions.rejudge import RejudgeService, _matching
from kf_oj.modules.submissions.service import SubmissionService


def test_only_official_targets_protect_the_board_and_block_settlement_until_cancelled():
    official, upsolve = uuid4(), uuid4()
    with create_engine("sqlite://").begin() as db:
        db.exec_driver_sql(
            "CREATE TABLE submissions (id, contest_key, upsolving, problem_version_id)"
        )
        db.exec_driver_sql(
            "CREATE TABLE evaluations "
            "(id, submission_id, is_current, state, verdict, problem_version_id)"
        )
        db.exec_driver_sql("CREATE TABLE rated_contests (key)")
        db.exec_driver_sql("CREATE TABLE rejudge_jobs (id, status)")
        db.exec_driver_sql(
            "CREATE TABLE rejudge_targets (job_id, submission_id, evaluation_id, skipped)"
        )
        db.exec_driver_sql(
            "INSERT INTO submissions VALUES (?, 'cup', 0, 'a'), (?, 'cup', 1, 'a')",
            (official.hex, upsolve.hex),
        )
        db.exec_driver_sql(
            "INSERT INTO evaluations SELECT id, id, 1, 'finished', 'accepted', 'a' FROM submissions"
        )
        filters = RejudgeFilters(verdicts=("accepted",))
        assert db.scalars(_matching(filters, scope="accepted_only")).all() == [upsolve]
        assert set(db.scalars(_matching(filters))) == {official, upsolve}

        db.exec_driver_sql("INSERT INTO rejudge_jobs VALUES (1, 'running'), (2, 'queued')")
        db.exec_driver_sql(
            "INSERT INTO rejudge_targets VALUES "
            "(1, ?, NULL, 0), (1, ?, 'done', 0), (2, ?, NULL, 0)",
            (official.hex, upsolve.hex, upsolve.hex),
        )
        session = LocalSession(db)
        assert asyncio.run(contest_settlement_blocker(session, "cup"))
        db.exec_driver_sql("UPDATE rejudge_jobs SET status='cancelled' WHERE id=1")
        assert asyncio.run(contest_settlement_blocker(session, "cup")) is None
        db.exec_driver_sql("INSERT INTO rated_contests VALUES ('cup')")
        assert db.scalars(_matching(filters)).all() == [upsolve]


def test_official_version_reveal_and_ratings_survive_publication_and_batch_rejudge(
    postgres_url, tmp_path
):
    async def exercise():
        _, policy = import_fixture(tmp_path / "problem")
        engine = create_async_engine(postgres_url)
        platform_role(engine)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        artifacts = ArtifactRepository(ArtifactStore(tmp_path / "artifacts"))
        problems = ProblemService(sessions, artifacts, policy)
        identity = IdentityService(sessions, lifetime_seconds=3600)
        submissions = SubmissionService(sessions, problems, artifacts, policy, ready_consumer)
        rejudge = RejudgeService(sessions, problems, policy, identity)
        maintenance = ProblemMaintenance(sessions, identity, MaintenanceAudit(), artifacts, policy)
        ratings = ContestRatings(sessions, identity)
        db = await connect(postgres_url)
        try:
            password = secrets.token_urlsafe(24)
            admin = await identity.create_account("cup_admin", password)
            await set_administrator(db, admin.account_id, True)
            login = await identity.login(admin.username, password, peer="fixture")
            actor = await identity.authenticate(login.token)
            first = await identity.create_account("cup_first", secrets.token_urlsafe(24))
            second = await identity.create_account("cup_second", secrets.token_urlsafe(24))
            version = await problems.import_directory(tmp_path / "problem")
            problem = await db.fetchval(
                "SELECT problem_id FROM problem_versions WHERE id=$1", version
            )
            now = datetime.now(UTC)
            start = now - timedelta(hours=1)
            await db.execute(
                """INSERT INTO scheduled_contests(key,title,starts_at,ends_at,is_rated)
                   VALUES('cup','Cup',$1,$2,true)""",
                start,
                now + timedelta(hours=1),
            )
            await db.execute("INSERT INTO contest_editor_problems VALUES ('cup',$1,0)", version)
            await db.execute(
                "INSERT INTO contest_entrants(account_id,contest_key) VALUES ($1,'cup'),($2,'cup')",
                first.account_id,
                second.account_id,
            )

            async def finish(sid, verdict):
                return await db.fetchval(
                    """UPDATE evaluations SET state='finished', verdict=$2,
                       final_report_digest=repeat('a',64), final_report='{}'
                       WHERE submission_id=$1 AND is_current RETURNING problem_version_id""",
                    sid,
                    verdict,
                )

            async def submit(owner, minute, verdict):
                receipt = await submissions.create(
                    owner,
                    CreateSubmission(
                        problem_version_id=version,
                        idempotency_key=uuid4(),
                        language="c17",
                        source="synthetic receipt only",
                        contest_key="cup" if minute else None,
                    ),
                )
                sid = receipt.submission_id
                if minute:
                    await db.execute(
                        "UPDATE submissions SET created_at=$1 WHERE id=$2",
                        start + timedelta(minutes=minute),
                        sid,
                    )
                await finish(sid, verdict)
                return sid

            winner = await submit(first, 20, "accepted")
            challenger = await submit(second, 10, "wrong_answer")
            practice = await submit(actor, None, "accepted")
            await db.execute("UPDATE scheduled_contests SET ends_at=$1 WHERE key='cup'", now)
            request = SettleContest(key="cup", title="Cup", ended_at=now)
            revision = await maintenance.revise(
                actor,
                problem,
                ReviseProblem(
                    operation_id=uuid4(),
                    expected_active_version_id=version,
                    expected_metadata_revision=0,
                    title="Revision B",
                    statement="Updated",
                    samples=(),
                    metadata={"tags": [], "difficulty": None},
                    auto_rejudge_scope="all",
                ),
            )
            job_id = revision.rejudge_job_id
            assert await db.fetch(
                "SELECT submission_id FROM rejudge_targets WHERE job_id=$1", job_id
            ) == [(practice,)]
            # Simulate a target snapshotted by the old publisher before the upgrade.
            await db.execute(
                """INSERT INTO rejudge_targets(job_id,submission_id,original_evaluation_id)
                   SELECT $1,submission_id,id FROM evaluations WHERE submission_id=$2""",
                job_id,
                winner,
            )
            await db.execute("UPDATE rejudge_jobs SET total_count=2 WHERE id=$1", job_id)
            await rejudge.dispatch()
            assert (await rejudge.detail(actor, job_id)).skipped_count == 1
            assert await finish(practice, "accepted") == revision.published_version_id

            async def standings():
                async with sessions() as session:
                    contest = await session.get(ScheduledContest, "cup")
                    board = await Board.load(session, contest, now)
                    frozen = await Board.load(session, contest, now, cutoff=start)
                    frozen.resolve()
                    assert frozen.snapshot().rows == board.snapshot().rows
                    return board.snapshot().rows

            leader, runner_up = await standings()
            assert (leader.account_id, leader.solved, leader.penalty_minutes) == (
                first.account_id,
                1,
                20,
            )
            assert leader.cells[0].first_blood and runner_up.solved == 0

            # An already-dispatched historical B result must not be credited to A.
            await db.execute(
                "UPDATE evaluations SET is_current=false WHERE submission_id=$1", winner
            )
            await db.execute(
                """INSERT INTO evaluations(id,submission_id,problem_version_id,rejudge_operation_id)
                   VALUES ($1,$2,$3,$4)""",
                uuid4(),
                winner,
                revision.published_version_id,
                uuid4(),
            )
            await finish(winner, "accepted")
            with pytest.raises(SettlementConflict, match="version differs"):
                await ratings.settle(actor, request)
            repaired = await rejudge.single(
                actor, winner, QueueSubmissionRejudge(operation_id=uuid4())
            )
            assert repaired.problem_version_id == version
            await finish(winner, "accepted")

            batch = CreateRejudgeJob(
                operation_id=uuid4(),
                expected_total=1,
                filters=RejudgeFilters(submission_ids=(challenger,)),
            )
            await rejudge.create(actor, batch)
            with pytest.raises(SettlementConflict, match="rejudges are pending"):
                await ratings.settle(actor, request)
            await rejudge.dispatch()
            with pytest.raises(SettlementConflict, match="evaluations are pending"):
                await ratings.settle(actor, request)
            assert await finish(challenger, "accepted") == version
            rows = await standings()
            assert [row.account_id for row in rows] == [second.account_id, first.account_id]
            settled = await ratings.settle(actor, request)
            changes = (await ratings.changes(actor, "cup", all_entries=True)).individuals
            assert [(c.name, c.rank) for c in changes] == [(r.username, r.rank) for r in rows]
            assert changes[0].new_rating > changes[1].new_rating

            assert (await rejudge.preview(actor, batch.filters)).total_count == 0
            with pytest.raises(RejudgeConflict):
                await rejudge.create(actor, batch.model_copy(update={"operation_id": uuid4()}))
            with pytest.raises(RejudgeConflict):
                await rejudge.single(actor, winner, QueueSubmissionRejudge(operation_id=uuid4()))
            assert await ratings.settle(actor, request) == settled
            assert await standings() == rows
        finally:
            await db.close()
            await engine.dispose()
            artifacts.store.close()

    asyncio.run(exercise())
