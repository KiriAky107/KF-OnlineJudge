"""Shared database admission lock and pending limits for submission evaluations."""

import logging
from enum import IntEnum
from time import monotonic_ns
from uuid import UUID

from sqlalchemy import event, func, select, text

from kf_oj.contracts.submissions import SubmissionCreated
from kf_oj.modules.submissions.models import Evaluation, SelfTest, Submission
from kf_oj.modules.submissions.public import SubmissionBusy

PENDING = ("queued", "claimed", "compiling", "running", "cancelling")
TERMINAL = ("finished", "cancelled", "failed")


class Priority(IntEnum):
    SELF_TEST = 10
    CONTEST = 7
    NORMAL = 4
    REJUDGE = 1


async def lock_submitter(session, account_id: UUID):
    # Keep duplicate retries out of the budget and byte store. Serialize only this account
    # until all digest locks are held, then take the global capacity lock last.
    await session.execute(
        text("SELECT pg_advisory_xact_lock(1262907474, :account)"),
        {"account": int.from_bytes(account_id.bytes[-4:], signed=True)},
    )


async def lock_admission(session):
    started = monotonic_ns()
    await session.execute(text("SELECT pg_advisory_xact_lock(1262907470, 0)"))
    acquired = monotonic_ns()

    @event.listens_for(session.sync_session, "after_transaction_end")
    def report_duration(_, transaction):
        if transaction.parent is None:
            logging.getLogger("kf_oj.admission").info(
                "admission_timing",
                extra={
                    "wait_us": (acquired - started) // 1000,
                    "held_us": (monotonic_ns() - acquired) // 1000,
                },
            )


async def check_pending_capacity(
    session, account_id: UUID, *, priority: Priority = Priority.REJUDGE
) -> None:
    total = await session.scalar(
        select(func.count()).select_from(Evaluation).where(Evaluation.state.in_(PENDING))
    )
    if total >= (48 if priority == Priority.REJUDGE else 64):
        raise SubmissionBusy("pending submission capacity exhausted")
    owned = await session.scalar(
        select(func.count())
        .select_from(Submission)
        .join(Evaluation, Evaluation.submission_id == Submission.id)
        .where(Submission.account_id == account_id, Evaluation.state.in_(PENDING))
    )
    if priority == Priority.NORMAL:
        normal = await session.scalar(
            select(func.count())
            .select_from(Submission)
            .join(Evaluation, Evaluation.submission_id == Submission.id)
            .where(
                Submission.account_id == account_id,
                Evaluation.state.in_(PENDING),
                Evaluation.priority == Priority.NORMAL,
            )
        )
        if normal >= 3:
            raise SubmissionBusy("account pending submission capacity exhausted")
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
