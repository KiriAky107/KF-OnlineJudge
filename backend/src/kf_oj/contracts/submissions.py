from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_validator

from kf_oj.contracts.difficulty import DifficultyKey
from kf_oj.contracts.judging import (
    MAX_SOURCE_BYTES,
    CompilationStatus,
    FailureCode,
    Identifier,
    Label,
    Measurement,
    Verdict,
    WireModel,
)
from kf_oj.contracts.judging_v2 import CheckerMessage, Language, ScoreRatio
from kf_oj.contracts.rejudge import RejudgeReason

EvaluationState = Literal[
    "queued", "claimed", "compiling", "running", "cancelling", "finished", "cancelled", "failed"
]


class CreateSubmission(WireModel):
    problem_version_id: Identifier
    language: Language
    idempotency_key: Identifier
    contest_key: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,79}$")] | None = None
    source: Annotated[
        str, Field(strict=True, min_length=1, max_length=MAX_SOURCE_BYTES, repr=False)
    ]

    @model_validator(mode="after")
    def bounded_source(self):
        try:
            if len(self.source.encode("utf-8")) > MAX_SOURCE_BYTES:
                raise ValueError("source exceeds byte policy")
        except UnicodeError:
            raise ValueError("source must be UTF-8") from None
        return self


class SubmissionCreated(WireModel):
    submission_id: Identifier
    evaluation_id: Identifier
    problem_version_id: Identifier
    language: Language
    state: EvaluationState
    created_at: datetime
    contest_key: str | None = None
    team_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    upsolving: bool = False


class QueueSubmissionRejudge(WireModel):
    operation_id: Identifier
    reason: RejudgeReason = ""


class SubmissionSummary(SubmissionCreated):
    # problem_version_id identifies the evaluation, as on submission receipts.
    submitted_problem_version_id: Identifier
    result_hidden: bool
    submitter: str | None = Field(default=None, exclude_if=lambda value: value is None)
    updated_at: datetime
    attempts: int
    verdict: Verdict | None
    failure_code: FailureCode | None


class PublicCaseResult(WireModel):
    position: int
    verdict: Verdict
    cpu_time_us: Measurement | None
    memory_peak_bytes: Measurement | None
    checker_message: CheckerMessage | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    score_ratio: ScoreRatio | None = Field(default=None, exclude_if=lambda value: value is None)


class PublicJudgement(WireModel):
    compilation_status: CompilationStatus
    diagnostics: Annotated[str, Field(max_length=65536)]
    diagnostics_truncated: bool
    cpu_time_us: Measurement | None
    memory_peak_bytes: Measurement | None
    cleanup_complete: bool
    cases: tuple[PublicCaseResult, ...]


class SubmissionDetail(SubmissionSummary):
    owned: bool = True
    result: PublicJudgement | None


class SubmissionEvaluationRevision(WireModel):
    evaluation_id: Identifier
    problem_version_id: Identifier
    created_at: datetime
    state: EvaluationState
    verdict: Verdict | None
    is_current: bool


class SubmissionEvaluationPage(WireModel):
    items: tuple[SubmissionEvaluationRevision, ...]
    next_after: Identifier | None


class SubmissionComparison(WireModel):
    left: SubmissionDetail
    right: SubmissionDetail
    left_source: Annotated[str, Field(max_length=MAX_SOURCE_BYTES, repr=False)]
    right_source: Annotated[str, Field(max_length=MAX_SOURCE_BYTES, repr=False)]
    same_version: bool


class SubmissionProblemVersion(WireModel):
    title: str
    available: bool


class SubmissionListItem(SubmissionSummary):
    problem_slug: Label | None
    problem_title: str | None
    problem_available: bool


class SubmissionPage(WireModel):
    items: tuple[SubmissionListItem, ...]
    next_after: str | None
    problem_versions: dict[Identifier, SubmissionProblemVersion] = Field(
        default_factory=dict, exclude_if=lambda value: not value
    )


class SubmissionActivityDay(WireModel):
    day: date
    count: Annotated[int, Field(ge=1)]


class SolvedDifficultyCounts(WireModel):
    easy: int = 0
    medium: int = 0
    hard: int = 0
    unrated: int = 0


class SubmissionActivity(WireModel):
    start: date
    end: date
    time_zone: Literal["Asia/Shanghai"] = "Asia/Shanghai"
    days: Annotated[tuple[SubmissionActivityDay, ...], Field(max_length=365)]
    solved_by_difficulty: SolvedDifficultyCounts | None = None
    solved_by_difficulty_key: dict[DifficultyKey, int] | None = None
    oi_score: Annotated[int | float, Field(ge=0)] | None = None


class ProblemSubmissionStatus(WireModel):
    solved: bool
    latest: SubmissionSummary | None


class SubmissionSource(WireModel):
    submission_id: Identifier
    language: Language
    source: Annotated[str, Field(max_length=MAX_SOURCE_BYTES, repr=False)]


class CancellationAccepted(WireModel):
    submission_id: Identifier
    evaluation_id: Identifier
    # Acceptance means Coordinator durably accepted intent, not that processes have stopped.
    accepted: Literal[True] = True
