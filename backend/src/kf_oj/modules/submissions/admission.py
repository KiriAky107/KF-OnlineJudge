"""Shared database admission lock and pending limits for submission evaluations."""

from uuid import UUID

from sqlalchemy import func, select, text

from kf_oj.contracts.submissions import SubmissionCreated
from kf_oj.modules.submissions.models import Evaluation, SelfTest, Submission
from kf_oj.modules.submissions.public import SubmissionBusy

PENDING = ("queued", "claimed", "compiling", "running", "cancelling")
TERMINAL = ("finished", "cancelled", "failed")


async def lock_admission(session):
    await session.execute(text("SELECT pg_advisory_xact_lock(1262907470, 0)"))


async def check_pending_capacity(session, account_id: UUID) -> None:
    total = await session.scalar(
        select(func.count()).select_from(Evaluation).where(Evaluation.state.in_(PENDING))
    )
    if total >= 64:
        raise SubmissionBusy("pending submission capacity exhausted")
    owned = await session.scalar(
        select(func.count())
        .select_from(Submission)
        .join(Evaluation, Evaluation.submission_id == Submission.id)
        .where(Submission.account_id == account_id, Evaluation.state.in_(PENDING))
    )
    owned_self = await session.scalar(
        select(func.count())
        .select_from(SelfTest)
        .join(Evaluation, Evaluation.self_test_id == SelfTest.id)
        .where(SelfTest.account_id == account_id, Evaluation.state.in_(PENDING))
    )
    if owned + owned_self >= 8:
        raise SubmissionBusy("account pending submission capacity exhausted")


def submission_receipt(submission, evaluation):
    return SubmissionCreated(
        submission_id=submission.id,
        evaluation_id=evaluation.id,
        problem_version_id=evaluation.problem_version_id,
        language=submission.language,
        state=evaluation.state,
        created_at=submission.created_at,
        contest_key=submission.contest_key,
        team_id=submission.team_id,
        upsolving=submission.upsolving,
    )
