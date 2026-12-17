from sqlalchemy import and_, func, or_, select

from kf_oj.contracts.judging import LeaseBinding
from kf_oj.modules.submissions.models import (
    Evaluation,
    JudgeAttempt,
    JudgeNode,
    JudgeNodeSession,
    SelfTest,
    Submission,
)


async def leased_submission(
    session,
    binding: LeaseBinding,
    token_hash: str,
    node_hash: str | None = None,
    session_epoch: int | None = None,
):
    return (
        await session.execute(
            select(Evaluation, JudgeAttempt, Submission, SelfTest)
            .join(JudgeAttempt, JudgeAttempt.id == Evaluation.current_attempt_id)
            .outerjoin(JudgeNode, JudgeNode.node_id == JudgeAttempt.node_id)
            .outerjoin(Submission, Submission.id == Evaluation.submission_id)
            .outerjoin(SelfTest, SelfTest.id == Evaluation.self_test_id)
            .where(
                Evaluation.id == binding.evaluation_id,
                Evaluation.state.in_(("claimed", "compiling", "running")),
                Evaluation.cancel_requested_at.is_(None),
                Evaluation.fencing_version == binding.fencing_version,
                JudgeAttempt.id == binding.attempt_id,
                JudgeAttempt.evaluation_id == Evaluation.id,
                JudgeAttempt.worker_id == binding.worker_id,
                JudgeAttempt.fencing_version == binding.fencing_version,
                JudgeAttempt.lease_token_hash == token_hash,
                JudgeAttempt.expires_at > func.clock_timestamp(),
                JudgeAttempt.revoked_at.is_(None),
                JudgeAttempt.session_epoch == session_epoch,
                or_(
                    JudgeAttempt.session_epoch.is_(None),
                    and_(
                        JudgeNode.session_epoch == JudgeAttempt.session_epoch,
                        select(JudgeNodeSession.node_id)
                        .where(
                            JudgeNodeSession.node_id == JudgeNode.node_id,
                            JudgeNodeSession.epoch == JudgeAttempt.session_epoch,
                            JudgeNodeSession.invalidated_at.is_(None),
                        )
                        .exists(),
                    ),
                ),
                or_(
                    JudgeAttempt.node_id.is_(None),
                    and_(
                        JudgeNode.deleted_at.is_(None),
                        JudgeNode.token_hash == node_hash,
                    ),
                ),
            )
        )
    ).one_or_none()
