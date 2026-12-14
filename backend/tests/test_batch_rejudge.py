"""Exercise filter snapshots and bounded rejudge admission against PostgreSQL."""

import asyncio
import secrets
from datetime import timedelta
from uuid import uuid4

import pytest
from conftest import connect, ready_consumer
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_maintenance_authority import set_administrator
from test_problems import import_fixture, platform_role

from kf_oj.contracts.rejudge import CreateRejudgeJob, RejudgeFilters
from kf_oj.contracts.submissions import CreateSubmission, QueueSubmissionRejudge
from kf_oj.infra.artifacts.repository import ArtifactRepository
from kf_oj.infra.artifacts.store import ArtifactStore
from kf_oj.modules.identity.service import IdentityService
from kf_oj.modules.problems.service import ProblemService
from kf_oj.modules.submissions.public import RejudgeConflict
from kf_oj.modules.submissions.rejudge import RejudgeService
from kf_oj.modules.submissions.service import SubmissionService


def test_batch_rejudge_filters_dispatches_without_duplicates_and_cancels_remainder(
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
        dispatcher_engine = create_async_engine(postgres_url)

        @event.listens_for(dispatcher_engine.sync_engine, "connect")
        def restrict_dispatch(connection, _):
            cursor = connection.cursor()
            cursor.execute("SET ROLE kf_oj_outbox")
            cursor.close()

        dispatcher = RejudgeService(
            async_sessionmaker(dispatcher_engine, expire_on_commit=False), problems, policy
        )
        db = await connect(postgres_url)

        async def finish(evaluation_id, verdict):
            async with db.transaction():
                await db.execute("SET LOCAL ROLE kf_oj_coordinator")
                await db.execute(
                    "UPDATE evaluations SET state='finished',verdict=$2 WHERE id=$1",
                    evaluation_id,
                    verdict,
                )

        try:
            owner = await identity.create_account("batch_owner", secrets.token_urlsafe(24))
            password = secrets.token_urlsafe(24)
            admin = await identity.create_account("batch_admin", password)
            await set_administrator(db, admin.account_id, True)
            login = await identity.login("batch_admin", password, peer="fixture")
            actor = await identity.authenticate(login.token)
            version = await problems.import_directory(tmp_path / "problem")

            async def submit(verdict):
                receipt = await submissions.create(
                    owner,
                    CreateSubmission(
                        problem_version_id=version,
                        idempotency_key=uuid4(),
                        language="c17",
                        source="synthetic submission, never executed",
                    ),
                )
                await finish(receipt.evaluation_id, verdict)
                return receipt

            old = await submit("wrong_answer")
            matching = [await submit("wrong_answer") for _ in range(9)]
            await submit("accepted")
            problem = await db.fetchval(
                "SELECT problem_id FROM submissions WHERE id=$1", old.submission_id
            )
            filters = RejudgeFilters(
                problem_id=problem,
                verdicts=("wrong_answer",),
                submitted_from=old.created_at + timedelta(microseconds=1),
            )
            preview = await rejudge.preview(actor, filters)
            assert preview.total_count == 9
            assert {item.submission_id for item in preview.samples} == {
                item.submission_id for item in matching
            }
            batch = CreateRejudgeJob(operation_id=uuid4(), filters=filters, expected_total=9)
            created, replay = await asyncio.gather(
                rejudge.create(actor, batch), rejudge.create(actor, batch)
            )
            assert created == replay
            assert (created.status, created.enqueued_count) == ("queued", 0)
            first = min(item.submission_id for item in matching)
            overlapping = await rejudge.create(
                actor,
                CreateRejudgeJob(
                    operation_id=uuid4(),
                    filters=RejudgeFilters(submission_ids=(first,)),
                    expected_total=1,
                ),
            )

            await dispatcher.dispatch()
            running = await rejudge.detail(actor, created.id)
            assert (running.status, running.enqueued_count, running.completed_count) == (
                "running",
                8,
                0,
            )
            with pytest.raises(RejudgeConflict, match="not terminal"):
                await rejudge.single(actor, first, QueueSubmissionRejudge(operation_id=uuid4()))
            await dispatcher.dispatch()
            skipped = await rejudge.detail(actor, overlapping.id)
            assert (skipped.status, skipped.enqueued_count, skipped.skipped_count) == (
                "completed",
                0,
                1,
            )

            cancelled = await rejudge.detail(actor, created.id, cancel=True)
            assert cancelled.status == "cancelled"
            evaluation = await db.fetchval(
                "SELECT id FROM evaluations WHERE submission_id=$1 AND is_current", first
            )
            await finish(evaluation, "accepted")
            await dispatcher.dispatch()
            final = await rejudge.detail(actor, created.id)
            assert (final.status, final.enqueued_count, final.completed_count) == (
                "cancelled",
                8,
                1,
            )
            assert (
                await db.fetchval(
                    """SELECT count(*) FROM outbox o JOIN evaluations e ON e.id=o.evaluation_id
                   WHERE e.rejudge_operation_id IS NOT NULL"""
                )
                == 8
            )

            # Coordinator exhaustion is dead-lettered, including permanent failures.
            await db.execute(
                "UPDATE rejudge_settings SET enabled=true,updated_at=now()-interval '1 minute'"
            )
            permanent = matching[-1]
            for receipt, failure in [(old, "sandbox_unavailable"), (permanent, "job_deadline")]:
                await db.execute(
                    """UPDATE evaluations SET state='failed',verdict='system_error',
                       failure_code=$2,dead_lettered_at=now(),updated_at=now()-interval '20 seconds'
                       WHERE submission_id=$1 AND is_current""",
                    receipt.submission_id,
                    failure,
                )
            await dispatcher.dispatch()
            compensated = await db.fetchrow(
                "SELECT id,max_attempts FROM evaluations WHERE submission_id=$1 AND is_current",
                old.submission_id,
            )
            assert compensated["id"] != old.evaluation_id and compensated["max_attempts"] == 1
            await db.execute(
                """UPDATE evaluations SET state='failed',verdict='system_error',
                   failure_code='lease_lost',dead_lettered_at=now(),
                   updated_at=now()-interval '20 seconds'
                   WHERE id=$1""",
                compensated["id"],
            )
            await dispatcher.dispatch()
            assert await db.fetch(
                "SELECT system_submission_id FROM rejudge_jobs WHERE trigger='auto_system_error'"
            ) == [(old.submission_id,)]
        finally:
            await db.close()
            await dispatcher_engine.dispose()
            await engine.dispose()
            artifacts.store.close()

    asyncio.run(exercise())


def test_processed_count_includes_skipped_without_completing_cancelled_jobs():
    from datetime import UTC, datetime

    from kf_oj.modules.submissions.rejudge import _advance, _view
    from kf_oj.modules.submissions.rejudge_models import RejudgeJob

    job = RejudgeJob(
        id=uuid4(),
        trigger="manual_batch",
        filters={},
        reason="",
        status="running",
        total_count=100,
        enqueued_count=80,
        completed_count=80,
        skipped_count=20,
        created_at=datetime.now(UTC),
    )
    _advance(job)
    assert job.status == "completed"
    assert _view(job, {}).model_dump()["processed_count"] == 100
    job.status = "cancelled"
    job.completed_count = 60
    _advance(job)
    assert job.status == "cancelled"
    assert _view(job, {}).processed_count == 80
