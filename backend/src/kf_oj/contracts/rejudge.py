from datetime import datetime
from typing import Annotated, Literal

from pydantic import (
    AwareDatetime,
    Field,
    StrictBool,
    StringConstraints,
    computed_field,
    model_validator,
)

from kf_oj.contracts.judging import Identifier, Verdict, WireModel

AutoRejudgeScope = Literal["none", "all", "accepted_only", "non_accepted_only"]
RejudgeTrigger = Literal[
    "manual_single", "manual_batch", "auto_problem_version", "auto_system_error"
]
RejudgeStatus = Literal["queued", "running", "completed", "cancelled"]
RejudgeReason = Annotated[str, StringConstraints(strip_whitespace=True, max_length=400)]


class RejudgeFilters(WireModel):
    problem_id: Identifier | None = None
    contest_id: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,79}$")] | None = None
    verdicts: Annotated[tuple[Verdict, ...], Field(max_length=len(Verdict))] = ()
    submission_ids: Annotated[tuple[Identifier, ...], Field(max_length=100)] = ()
    submitted_from: AwareDatetime | None = None
    submitted_before: AwareDatetime | None = None

    @model_validator(mode="after")
    def valid_window(self):
        if self.submitted_from and self.submitted_before:
            if self.submitted_from >= self.submitted_before:
                raise ValueError("submission time range is empty")
        return self


class RejudgeSample(WireModel):
    submission_id: Identifier
    problem_id: Identifier
    contest_id: str | None
    verdict: Verdict | None
    submitted_at: datetime


class RejudgePreview(WireModel):
    total_count: int
    samples: tuple[RejudgeSample, ...]


class CreateRejudgeJob(WireModel):
    operation_id: Identifier
    filters: RejudgeFilters
    expected_total: Annotated[int, Field(strict=True, ge=1)]
    reason: RejudgeReason = ""


class RejudgeJobView(WireModel):
    id: Identifier
    trigger: RejudgeTrigger
    filters: RejudgeFilters
    target_version_id: Identifier | None
    scope: AutoRejudgeScope | None
    total_count: int
    enqueued_count: int
    completed_count: int
    skipped_count: int
    created_by: Identifier | None
    operator: str | None
    reason: RejudgeReason
    status: RejudgeStatus
    created_at: datetime

    @computed_field
    @property
    def processed_count(self) -> int:
        return self.completed_count + self.skipped_count


class RejudgeJobPage(WireModel):
    items: tuple[RejudgeJobView, ...]
    next_before: Identifier | None


class SetSystemErrorRejudge(WireModel):
    enabled: StrictBool


class SystemErrorRejudgeSettings(SetSystemErrorRejudge):
    updated_by: Identifier | None
    updated_at: datetime | None
