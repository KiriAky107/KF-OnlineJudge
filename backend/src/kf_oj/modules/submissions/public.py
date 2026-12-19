from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from kf_oj.contracts.judging import ArtifactReference, Verdict
from kf_oj.contracts.learning_model import (
    ChatSubmissionDetails,
    ChatSubmissionSummary,
    ReviewEvaluationCategory,
)
from kf_oj.contracts.profiles import ProfileAchievement, ProfileSolvedProblem, ProfileSubmission
from kf_oj.contracts.submission_evidence import SubmissionCodeEvidence, SubmissionSourceExcerpt
from kf_oj.contracts.submissions import SubmissionActivity

from . import commands as commands
from .cluster import HEARTBEAT_TTL as HEARTBEAT_TTL
from .cluster import NodeAdministrator as NodeAdministrator
from .cluster import NodeConflict as NodeConflict
from .cluster import NodeRejected as NodeRejected
from .cluster import change_node as change_node
from .cluster import cluster_view as cluster_view
from .cluster import create_node as create_node
from .cluster import record_heartbeat as record_heartbeat
from .registration import UnauthorizedConfiguration as UnauthorizedConfiguration
from .registration import issue_enrollment as issue_enrollment
from .registration import prepare_reset as prepare_reset
from .registration import record_pulse as record_pulse
from .registration import register_node as register_node
from .registration import revoke_enrollment as revoke_enrollment
from .registration import update_node_policy as update_node_policy
from .registration import update_strategy as update_strategy
from .shadow import shadow_cluster as shadow_cluster


async def judge_group_available(session, group: str, version_ids) -> bool:
    from kf_oj.modules.problems.public import contest_judging_requirements

    from .cluster import group_available

    requirements = await contest_judging_requirements(session, version_ids)
    return len(requirements) == len(version_ids) and await group_available(
        session, group, requirements
    )


class CancelUnavailable(ValueError):
    pass


JudgeReady = Callable[[], Awaitable[bool]]


class CancellationPort(Protocol):
    async def cancel(self, evaluation_id: UUID) -> bool: ...


class SubmissionUnavailable(ValueError):
    pass


class RejudgeConflict(ValueError):
    pass


class AdmissionUnavailable(SubmissionUnavailable):
    def __init__(self, reason: Literal["judge", "problem", "language"]):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class DiagnosticSourceReference:
    submission_id: UUID
    problem_version_id: UUID
    language: str
    artifact: ArtifactReference


async def owned_diagnostic_source(
    session, account_id: UUID, submission_id: UUID, version_id: UUID
) -> DiagnosticSourceReference:
    """Project sealed metadata; never read source here or grant execution on its own."""
    from sqlalchemy import select

    from kf_oj.contracts.judging import MAX_SOURCE_BYTES
    from kf_oj.infra.artifacts.models import Artifact

    from .models import Submission

    row = (
        await session.execute(
            select(Submission.language, Artifact.digest, Artifact.bytes)
            .join(Artifact, Artifact.digest == Submission.source_digest)
            .where(
                Submission.id == submission_id,
                Submission.account_id == account_id,
                Submission.problem_version_id == version_id,
                Submission.language.in_(("c17", "cpp20")),
                Artifact.state == "ready",
                Artifact.bytes.between(1, MAX_SOURCE_BYTES),
            )
        )
    ).one_or_none()
    if row is None:
        raise SubmissionUnavailable("diagnostic source unavailable")
    language, digest, size = row
    return DiagnosticSourceReference(
        submission_id, version_id, language, ArtifactReference(digest=digest, bytes=size)
    )


async def reviewed_diagnostic_reference(
    session,
    *,
    submission_id: UUID,
    evaluation_id: UUID,
    version_id: UUID,
    language: str,
    accepted_report_sha256: str,
    source: ArtifactReference,
) -> bool:
    """Require the coordinator's clean final acceptance for the exact source."""
    from sqlalchemy import and_, select

    from kf_oj.infra.artifacts.models import Artifact

    from .models import Evaluation, JudgeAttempt, Submission

    return bool(
        await session.scalar(
            select(Submission.id)
            .join(Evaluation, Evaluation.submission_id == Submission.id)
            .join(
                JudgeAttempt,
                and_(
                    JudgeAttempt.evaluation_id == Evaluation.id,
                    JudgeAttempt.id == Evaluation.current_attempt_id,
                ),
            )
            .join(Artifact, Artifact.digest == Submission.source_digest)
            .where(
                Submission.id == submission_id,
                Submission.problem_version_id == version_id,
                Submission.language == language,
                Evaluation.id == evaluation_id,
                Evaluation.is_current.is_(True),
                Evaluation.state == "finished",
                Evaluation.verdict == Verdict.ACCEPTED,
                Evaluation.failure_code.is_(None),
                Evaluation.final_report.is_not(None),
                Evaluation.final_report_digest == accepted_report_sha256,
                JudgeAttempt.report_digest == accepted_report_sha256,
                JudgeAttempt.cleanup_complete.is_(True),
                JudgeAttempt.revoked_at.is_not(None),
                Artifact.digest == source.digest,
                Artifact.bytes == source.bytes,
                Artifact.state == "ready",
            )
        )
    )


class WorkerAccessDenied(ValueError):
    """Never reveal whether the evaluation, attempt or artifact exists."""


class WorkerReadBusy(ValueError):
    pass


class IdempotencyConflict(ValueError):
    pass


class SubmissionBusy(ValueError):
    pass


@dataclass(frozen=True)
class LearningRecord:
    submission_id: UUID
    evaluation_id: UUID
    problem_id: UUID
    version_id: UUID
    created_at: datetime
    state: str
    verdict: str | None
    failure_code: str | None


@dataclass(frozen=True)
class LearningHistory:
    records: tuple[LearningRecord, ...]
    truncated: bool


async def learning_records(
    session,
    principal,
    *,
    since: datetime,
    as_of: datetime | None = None,
    limit: int = 500,
    problem_ids: tuple[UUID, ...] = (),
    submission_id: UUID | None = None,
    anchor_submission_id: UUID | None = None,
) -> LearningHistory:
    from .learning_queries import records

    return await records(
        session,
        principal,
        since=since,
        as_of=as_of,
        limit=limit,
        problem_ids=problem_ids,
        submission_id=submission_id,
        anchor_submission_id=anchor_submission_id,
    )


async def recent_practice_versions(
    session, principal, *, since: datetime, as_of: datetime | None = None
) -> tuple[UUID, ...]:
    from .learning_queries import recent_versions

    return await recent_versions(session, principal, since=since, as_of=as_of)


async def owned_review_evaluation_category(
    session,
    principal,
    *,
    submission_id: UUID,
    evaluation_id: UUID,
    problem_version_id: UUID,
    as_of: datetime,
) -> ReviewEvaluationCategory | None:
    from .learning_queries import review_evaluation_category

    return await review_evaluation_category(
        session,
        principal,
        submission_id=submission_id,
        evaluation_id=evaluation_id,
        problem_version_id=problem_version_id,
        as_of=as_of,
    )


async def owned_guided_submission_details(
    session,
    principal,
    *,
    submission_id: UUID,
    problem_version_id: UUID,
    as_of: datetime,
) -> ChatSubmissionDetails | None:
    from .learning_queries import guided_submission_details

    return await guided_submission_details(
        session,
        principal,
        submission_id=submission_id,
        problem_version_id=problem_version_id,
        as_of=as_of,
    )


async def owned_submission_version(session, principal, submission_id: UUID) -> UUID | None:
    from sqlalchemy import select

    from .models import Submission

    return await session.scalar(
        select(Submission.problem_version_id).where(
            Submission.id == submission_id, Submission.account_id == principal.account_id
        )
    )


async def accepted_versions(
    session, principal, version_ids: set[UUID], *, as_of: datetime | None = None
) -> set[UUID]:
    from .learning_queries import accepted

    return await accepted(session, principal, version_ids, as_of=as_of)


@dataclass(frozen=True, slots=True)
class CatalogStatistics:
    total: int
    verdict_counts: dict[Verdict, int]


def catalog_progress(principal):
    from .queries import catalog_progress as progress

    return progress(principal)


async def version_acceptance_rates(session, visible_versions) -> dict[UUID, float]:
    from .queries import version_counts

    return await version_counts(session, visible_versions)


async def catalog_statistics(
    session, problem_ids: tuple[UUID, ...]
) -> dict[UUID, CatalogStatistics]:
    from .queries import catalog_counts

    return await catalog_counts(session, problem_ids)


@dataclass(frozen=True, slots=True)
class LearningPractice:
    last_attempt_at: datetime
    last_accepted_at: datetime | None
    first_accepted_at: datetime | None = None


async def learning_practice(
    session, principal, version_ids: set[UUID], *, as_of: datetime
) -> dict[UUID, LearningPractice]:
    from .learning_queries import practice

    return await practice(session, principal, version_ids, as_of=as_of)


async def learning_progress(
    session, principal, version_ids: set[UUID], *, since: datetime, as_of: datetime | None = None
) -> dict[UUID, LearningProgress]:
    from .learning_queries import progress

    return await progress(session, principal, version_ids, since=since, as_of=as_of)


async def learning_item_activity(
    session,
    principal,
    items: tuple[tuple[UUID, UUID, datetime], ...],
    *,
    as_of: datetime,
) -> dict[UUID, bool]:
    """Return attempted item IDs and whether each has a pass within its plan window."""
    from .learning_queries import training_item_activity

    return await training_item_activity(session, principal, items, as_of=as_of)


async def team_training_verdict_totals(
    session, cohort, version_ids: set[UUID], *, as_of: datetime
) -> dict[UUID, dict[str, int]]:
    """Return verdict totals over a server-selected learning cohort."""
    from .learning_queries import team_verdict_totals

    return await team_verdict_totals(session, cohort, version_ids, as_of=as_of)


async def learning_prerequisite_evidence(
    session, owner_id: UUID, tags: list[str], *, as_of: datetime
):
    from .learning_queries import prerequisite_evidence

    return await prerequisite_evidence(session, owner_id, tags, as_of=as_of)


async def hidden_training_snapshot_submissions(
    session,
    principal,
    version_ids: set[UUID],
    evidence_ids: set[UUID],
    *,
    created_at: datetime,
    as_of: datetime,
) -> dict[UUID, UUID]:
    from .learning_queries import hidden_snapshot_submissions

    return await hidden_snapshot_submissions(
        session, principal, version_ids, evidence_ids, created_at=created_at, as_of=as_of
    )


@dataclass(frozen=True, slots=True)
class TrainingAcceptanceTotals:
    exercises: int = 0
    attempted: int = 0
    accepted: int = 0
    hinted: int = 0
    hinted_accepted: int = 0


async def training_acceptance_totals(session, cohort) -> dict[str, TrainingAcceptanceTotals]:
    """Count attempts, passes and earlier hint exposure in a fixed observation window."""
    from .learning_queries import acceptance_totals

    return await acceptance_totals(session, cohort)


async def public_self_test_comparison_totals(
    session, start: datetime, end: datetime
) -> dict[bool, tuple[int, int, int]]:
    """Count byte-comparable public sample runs without exposing source or output."""
    from .learning_queries import self_test_comparison_totals

    return await self_test_comparison_totals(session, start, end)


@dataclass(frozen=True)
class LearningProgress:
    status: str
    evidence: tuple[LearningRecord, ...]


class SubmissionEvidencePort(Protocol):
    async def chat_submission_summary(
        self,
        session,
        principal,
        *,
        as_of: datetime,
        problem_version_id: UUID | None,
        submission_id: UUID | None,
    ) -> ChatSubmissionSummary | None: ...

    async def owned_source_excerpt(
        self, principal, submission_id: UUID, start_line: int, end_line: int
    ) -> SubmissionSourceExcerpt: ...

    async def learning_code_evidence(
        self,
        session,
        principal,
        *,
        since: datetime,
        as_of: datetime,
        problem_ids: tuple[UUID, ...],
        submission_id: UUID | None,
        comparison: bool,
        collect_control_flow: bool = False,
    ) -> SubmissionCodeEvidence | None: ...


@dataclass(frozen=True, slots=True)
class ContestAttempt:
    account_id: UUID
    version_id: UUID
    created_at: datetime
    verdict: Verdict | None
    pending: bool
    score: int | float | None
    upsolving: bool
    team_id: UUID | None = None


async def contest_settlement_blocker(session, key: str) -> str | None:
    """Caller holds the exclusive rating settlement lock through the standings snapshot."""
    from .rejudge import settlement_blocker

    return await settlement_blocker(session, key)


async def queue_problem_version_rejudge(session, actor, problem_id, version_id, scope):
    """Snapshot the affected submissions within the publishing transaction."""
    from .rejudge import create_problem_version_rejudge

    return await create_problem_version_rejudge(session, actor, problem_id, version_id, scope)


@dataclass(frozen=True, slots=True)
class ContestProblemTotals:
    attempted: int
    solved: int
    upsolved: int
    attempts: int
    passed: int
    team_attempts: int
    team_solved: int


async def contest_problem_totals(
    session, key, starts_at, ends_at, now, account_id, *, team_id, team_mode, cutoff, include_board
) -> dict[UUID, ContestProblemTotals]:
    from .contest_queries import problem_totals

    return await problem_totals(
        session, key, starts_at, ends_at, now, account_id, team_id, team_mode, cutoff, include_board
    )


def contest_attempts(session, key, starts_at, ends_at, *, scoring, account_id=None):
    from .contest_queries import attempts

    return attempts(session, key, starts_at, ends_at, scoring=scoring, account_id=account_id)


async def contest_submission_page(session, key, principal, after, limit, *, scoring, hidden):
    from .contest_queries import page

    return await page(session, key, principal, after, limit, scoring=scoring, hidden=hidden)


ReviewSourceReader = Callable[[ArtifactReference], Awaitable[bytes]]


async def latest_owned_submissions(
    session, principal, problem_version_id: UUID | None, limit: int
) -> list[dict]:
    from .queries import latest_owned_submissions as read

    return await read(session, principal, problem_version_id, limit)


async def owned_submission_review(
    session,
    principal,
    submission_id: UUID,
    *,
    authorize: Callable[[UUID], Awaitable[None]],
    read_source: ReviewSourceReader | None,
) -> dict:
    from .queries import owned_submission_review as read

    return await read(session, principal, submission_id, authorize, read_source)


async def profile_activity(session, owner_id: UUID, *, is_owner: bool) -> SubmissionActivity:
    from .queries import SubmissionQueries

    return await SubmissionQueries.profile_activity(session, owner_id, is_owner=is_owner)


async def profile_submissions(
    session, owner_id: UUID, *, is_owner: bool
) -> tuple[ProfileSubmission, ...]:
    from .queries import profile_submissions as read

    return await read(session, owner_id, is_owner=is_owner)


async def profile_recent_solved(session, owner_id: UUID) -> tuple[ProfileSolvedProblem, ...]:
    from .queries import profile_recent_solved as read

    return await read(session, owner_id)


async def profile_achievements(
    session, owner_id: UUID, *, is_owner: bool
) -> tuple[ProfileAchievement, ...]:
    from .queries import profile_achievements as read

    return await read(session, owner_id, is_owner=is_owner)
