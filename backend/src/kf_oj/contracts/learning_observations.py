from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, computed_field

from kf_oj.contracts.diagnostic import DiagnosticObservation, UbsanObservation
from kf_oj.contracts.diagnostic_batch import BatchDiagnosticOutcome
from kf_oj.contracts.judging import Digest, FailureCode, WireModel

DiagnosticMethod = Literal["optimization", "ubsan", "differential", "boundary"]
DiagnosticCohort = Literal["all", "linked_review", "unlinked"]


class DiagnosticExecutorSettings(WireModel):
    factory_config_sha256: Digest
    admission_sha256: Digest


class DiagnosticExecutionProfile(DiagnosticExecutorSettings):
    tool: Literal["public-sample-v1", "registered-batch-v1"]
    configuration_sha256: Digest
    sandbox_wall_budget_us: Annotated[int, Field(strict=True, gt=0)]


class DiagnosticReviewContext(WireModel):
    run_id: UUID
    skill_version_id: UUID
    configuration_sha256: Digest


class DiagnosticExecutionEvidence(WireModel):
    """One recorded outcome for an owner-scoped request. Older records may lack provenance."""

    request_id: UUID
    submission_id: UUID
    problem_version_id: UUID
    method: DiagnosticMethod
    sample_ordinal: int | None
    batch_manifest_sha256: Digest | None
    state: Literal["observed", "failed"]
    result: DiagnosticObservation | UbsanObservation | BatchDiagnosticOutcome | FailureCode
    execution_started_at: AwareDatetime | None
    finished_at: AwareDatetime
    execution_profile: DiagnosticExecutionProfile | None
    review_context: DiagnosticReviewContext | None

    @computed_field
    @property
    def claim_to_finish_ms(self) -> int | None:
        """Elapsed milliseconds when both database timestamps define a measurable interval."""
        if self.execution_started_at is None or self.finished_at < self.execution_started_at:
            return None
        return round((self.finished_at - self.execution_started_at).total_seconds() * 1000)


class DiagnosticObservationCount(WireModel):
    """One observation per completed diagnostic request, including repeat executions.

    Optimization considers an O2 pass or a paired O2/O0 result, with differing verdicts
    counted as findings. UBSan considers non-compilation verdicts and counts recorded findings.
    Differential considers accepted, wrong_answer and both reduction outcomes, counting
    wrong_answer and reduction_verified. Boundary considers completed, runtime_error and
    resource_limit, counting resource_limit. All denominators require an execution profile.
    """

    method: DiagnosticMethod
    observed_count: int
    untracked_count: int
    eligible_count: int
    finding_count: int
    mean_claim_to_finish_ms: int | None
    max_sandbox_budget_us: int | None

    @computed_field
    @property
    def finding_rate(self) -> float | None:
        """Findings / eligible executions with a recorded profile. Null for an empty denominator."""
        return self.finding_count / self.eligible_count if self.eligible_count else None


class DiagnosticObservations(WireModel):
    """Completions in [start_at, end_at), grouped by method and verified review linkage."""

    start_at: AwareDatetime
    end_at: AwareDatetime
    cohort: DiagnosticCohort
    items: tuple[DiagnosticObservationCount, ...]


TrainingDraftPurpose = Literal["focused_training", "periodic_review"]
PracticeCohort = Literal["direct", "assistant_saved", "shared"]
SelfTestCohort = Literal["direct_sample", "diagnostic_sample"]


class TrainingDraftCount(WireModel):
    """Successful 1–10 item assistant drafts completed in the window, excluding searches."""

    purpose: TrainingDraftPurpose
    draft_count: int
    saved_count: int

    @computed_field
    @property
    def save_rate(self) -> float | None:
        """Drafts linked to a saved plan by the cutoff / drafts. Null for an empty denominator."""
        return self.saved_count / self.draft_count if self.draft_count else None


class _FollowUpCount(WireModel):
    attempted_count: int
    accepted_count: int

    @computed_field
    @property
    def acceptance_rate(self) -> float | None:
        """Pairs passing / pairs with an eligible attempt in seven days. Null if none attempted."""
        return self.accepted_count / self.attempted_count if self.attempted_count else None


class PracticeAcceptanceCount(_FollowUpCount):
    """Follow-up by plan origin. Direct creation describes the plan, not independent work."""

    cohort: PracticeCohort
    exercise_count: int


class PracticeHintAcceptanceCount(_FollowUpCount):
    """Same pairs grouped by recorded L1–L3 hints before the first eligible submission."""

    hint_before_first_attempt: bool


class SelfTestComparisonCount(WireModel):
    """Public-sample self-tests with final reports, grouped by verified diagnostic linkage.

    A comparison requires a successful execution, matching attempt and case, and complete
    captured stdout without truncation or UTF-8 replacement characters. The expected digest
    is fixed when the server binds the public sample. Direct samples have no verified link.
    """

    cohort: SelfTestCohort
    completed_count: int
    compared_count: int
    mismatch_count: int

    @computed_field
    @property
    def mismatch_rate(self) -> float | None:
        """Byte mismatches / bound, complete, comparable outputs. Null for an empty denominator."""
        return self.mismatch_count / self.compared_count if self.compared_count else None


class PracticeObservations(WireModel):
    """Follow-up counts use mature seven-day windows ending in [start_at, end_at).

    Each account and problem version contributes its earliest qualifying plan in the cohort
    window. Prior verified passes are excluded. Attempts require original, ordinary final
    evaluations with receipts. Absence of a recorded hint or diagnostic link leaves other
    assistance unknown. Independently assessed samples require separate controlled records.
    """

    start_at: AwareDatetime
    end_at: AwareDatetime
    follow_up_days: int
    drafts: tuple[TrainingDraftCount, ...]
    practice: tuple[PracticeAcceptanceCount, ...]
    hint_exposure: tuple[PracticeHintAcceptanceCount, ...]
    self_tests: tuple[SelfTestComparisonCount, ...]
