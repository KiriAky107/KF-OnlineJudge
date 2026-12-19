"""Bounded administrator projections and immutable operation receipts, separate from judging."""

import base64
from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, StrictBool, field_validator, model_validator

from kf_oj.contracts import judging_v2 as v2
from kf_oj.contracts.admin_problems import CandidatePreview
from kf_oj.contracts.judging import MAX_SOURCE_BYTES, Identifier, Label, Version, WireModel
from kf_oj.contracts.judging_v2 import Language
from kf_oj.contracts.problem_io import ProblemIO
from kf_oj.contracts.problem_learning import LearningMetadataUpdate, LearningMetadataView
from kf_oj.contracts.problems import ProblemDetail, ProblemSummary, PublicSample
from kf_oj.contracts.rejudge import AutoRejudgeScope

MaintenanceAction = Literal["publish", "disable", "restore"]
AuditAction = Literal[
    "upload_created",
    "upload_received",
    "import_ready",
    "import_failed",
    "import_discarded",
    "import_expired",
    "published",
    "disabled",
    "restored",
    "learning_metadata_updated",
    "authority_bootstrap",
    "authority_grant",
    "authority_revoke",
    "authority_enable",
    "authority_disable",
]


Visibility = Literal["public", "hidden", "contest_only"]


class CheckerPolicy(WireModel):
    max_time_ms: v2.CheckerTime
    max_memory_mb: v2.CheckerMemory
    default_time_ms: v2.CheckerTime
    default_memory_mb: v2.CheckerMemory


LanguageSelection = Annotated[tuple[Language, ...], Field(min_length=1, max_length=4)]
TEST_FILE_BYTES = 1024**2
TEST_UPLOAD_BYTES = 8 * 1024**2
TEST_PREVIEW_BYTES = 512
TestFilename = Annotated[str, Field(max_length=128)]
TestData = Annotated[str, Field(max_length=4 * ((TEST_UPLOAD_BYTES + 2) // 3))]
ProblemSource = Annotated[str, Field(max_length=160, pattern=r"^[^\x00-\x1f\x7f]*$")]


class SetProblemVisibility(WireModel):
    visibility: Visibility


class AuthoringCase(WireModel):
    input: Annotated[str, Field(max_length=65536)]
    output: Annotated[str, Field(max_length=65536)]


class TestFile(WireModel):
    name: TestFilename
    data: TestData


class TestFileUpload(WireModel):
    files: Annotated[tuple[TestFile, ...], Field(max_length=512)] = ()
    archive: TestData | None = None


class UploadedTestCase(WireModel):
    input_file: TestFile
    output_file: TestFile


class PreparedTestCases(WireModel):
    cases: Annotated[tuple[UploadedTestCase, ...], Field(min_length=1, max_length=256)]


class ExistingTestCase(WireModel):
    case_id: Identifier


class TestCaseInfo(ExistingTestCase):
    input_name: str
    output_name: str
    input_bytes: int
    output_bytes: int


class TestCasePreview(WireModel):
    input_prefix: str
    output_prefix: str


class AuthoringFields(ProblemIO):
    judge_case_mode: v2.JudgeCaseMode | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    user_extra_files: v2.ExtraFiles | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    judge_extra_files: v2.ExtraFiles | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    code_templates: v2.CodeTemplates | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    judge_mode: v2.JudgeMode | None = Field(default=None, exclude_if=lambda value: value is None)
    checker_score_unit: v2.ScoreUnit | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    checker_language: Literal["cpp20"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    checker_source: (
        Annotated[str, Field(min_length=1, max_length=MAX_SOURCE_BYTES, pattern=r"^[^\x00]*$")]
        | None
    ) = Field(default=None, exclude_if=lambda value: value is None, repr=False)
    checker_time_limit_ms: v2.CheckerTime | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    checker_memory_limit_mb: v2.CheckerMemory | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    source: ProblemSource | None = Field(default=None, exclude_if=lambda value: value is None)
    time_limit_ms: Annotated[int, Field(strict=True, ge=1, le=60000)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    memory_limit_mb: Annotated[int, Field(strict=True, ge=1, le=2048)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def checker_configuration(self):
        if (
            self.checker_source is not None
            and len(self.checker_source.encode("utf-8")) > MAX_SOURCE_BYTES
        ):
            raise ValueError("checker source exceeds byte limit")
        if self.judge_mode == v2.JudgeMode.INTERACTIVE and self.io_mode != "stdio":
            raise ValueError("interactive judging requires standard IO")
        if self.judge_mode == v2.JudgeMode.STANDARD and any(
            value is not None
            for value in (
                self.checker_source,
                self.checker_score_unit,
                self.checker_language,
                self.checker_time_limit_ms,
                self.checker_memory_limit_mb,
            )
        ):
            raise ValueError("standard judging takes no checker configuration")
        return self

    @field_validator("samples", check_fields=False)
    @classmethod
    def validate_samples(cls, samples):
        for sample in samples:
            for encoded in (sample.input, sample.output):
                raw = base64.b64decode(encoded, validate=True)
                if len(raw) > 65536 or base64.b64encode(raw).decode("ascii") != encoded:
                    raise ValueError("invalid public sample")
        return samples


class CreateProblem(SetProblemVisibility, AuthoringFields):
    operation_id: Identifier
    slug: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")]
    title: Annotated[str, Field(min_length=1, max_length=160, pattern=r"^[^\x00]*$")]
    statement: Annotated[str, Field(min_length=1, max_length=262144, pattern=r"^[^\x00]*$")]
    languages: LanguageSelection
    cases: Annotated[tuple[AuthoringCase, ...], Field(max_length=16)] = Field(
        default=(), exclude_if=lambda value: not value
    )
    test_cases: Annotated[tuple[UploadedTestCase, ...], Field(max_length=256)] = Field(
        default=(), exclude_if=lambda value: not value
    )
    samples: Annotated[tuple[PublicSample, ...], Field(max_length=10)] = Field(
        default=(), exclude_if=lambda value: not value
    )
    metadata: LearningMetadataUpdate | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def one_case_mode(self):
        if bool(self.cases) == bool(self.test_cases):
            raise ValueError("choose manual or uploaded test cases")
        return self


class MaintainedProblem(WireModel):
    visibility: Visibility = "public"
    id: Identifier
    slug: Label
    enabled: StrictBool
    active_version_id: Identifier | None
    revision: Annotated[int, Field(strict=True, ge=0)]
    title: Annotated[str | None, Field(max_length=160)]
    created_at: datetime


class MaintainedProblemPage(WireModel):
    schema_version: Version = 1
    items: Annotated[tuple[MaintainedProblem, ...], Field(max_length=100)]
    next_after: Label | None


class MaintainedVersion(ProblemSummary):
    published_at: datetime
    case_count: Annotated[int, Field(strict=True, ge=1, le=256)]


class MaintainedVersionPage(WireModel):
    schema_version: Version = 1
    items: Annotated[tuple[MaintainedVersion, ...], Field(max_length=100)]
    next_before: Annotated[int | None, Field(strict=True, ge=1)]


class PublishCandidate(WireModel):
    schema_version: Version = 1
    operation_id: Identifier
    import_operation_id: Identifier
    candidate_id: Identifier
    expected_active_version_id: Identifier | None


class ProblemEditor(WireModel):
    judge_case_mode: v2.JudgeCaseMode = v2.JudgeCaseMode.ALL
    user_extra_files: v2.ExtraFiles = Field(default_factory=dict)
    judge_extra_files: v2.ExtraFiles = Field(default_factory=dict)
    enabled: StrictBool
    detail: ProblemDetail
    metadata: LearningMetadataView
    case_count: Annotated[int, Field(ge=1, le=256)]
    test_cases: tuple[TestCaseInfo, ...] = ()
    checker_score_unit: v2.ScoreUnit | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    checker_source: str | None = Field(
        default=None, exclude_if=lambda value: value is None, repr=False
    )
    checker_language: Literal["cpp20"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    checker_time_limit_ms: v2.CheckerTime | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    checker_memory_limit_mb: v2.CheckerMemory | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class ReviseProblem(AuthoringFields):
    schema_version: Version = 1
    auto_rejudge_scope: AutoRejudgeScope = Field(
        default="none", exclude_if=lambda value: value == "none"
    )
    operation_id: Identifier
    expected_active_version_id: Identifier
    languages: LanguageSelection | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    expected_metadata_revision: Annotated[int, Field(strict=True, ge=0)]
    title: Annotated[str, Field(min_length=1, max_length=160)]
    statement: Annotated[str, Field(min_length=1, max_length=262144)]
    samples: Annotated[tuple[PublicSample, ...], Field(max_length=10)]
    metadata: LearningMetadataUpdate
    test_cases: (
        Annotated[
            tuple[ExistingTestCase | UploadedTestCase | AuthoringCase, ...],
            Field(min_length=1, max_length=256),
        ]
        | None
    ) = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def bounded_content(self):
        if (
            not self.title.strip()
            or not self.statement.strip()
            or "\x00" in self.title + self.statement
            or len(self.statement.encode("utf-8")) > 262144
        ):
            raise ValueError("invalid public text")
        return self


class ChangeProblemAvailability(WireModel):
    schema_version: Version = 1
    operation_id: Identifier
    expected_active_version_id: Identifier
    expected_enabled: StrictBool


class MaintenanceReceipt(WireModel):
    schema_version: Version = 1
    operation_id: Identifier
    action: MaintenanceAction
    completed_at: datetime
    problem: MaintainedProblem
    published_version_id: Identifier | None = None
    rejudge_job_id: Identifier | None = Field(default=None, exclude_if=lambda value: value is None)


class MaintenanceAuditEvent(WireModel):
    id: Identifier
    created_at: datetime
    actor_kind: Literal["account", "operator"]
    actor_id: Identifier | None
    operator_name: Annotated[str | None, Field(max_length=63)]
    authorization_version: Annotated[str, Field(pattern=r"^[1-9][0-9]{0,18}$")]
    operation_id: Identifier
    action: AuditAction
    target_id: Identifier | None
    result: Literal["committed"] = "committed"


class MaintenanceAuditPage(WireModel):
    schema_version: Version = 1
    items: Annotated[tuple[MaintenanceAuditEvent, ...], Field(max_length=100)]
    next_before: Annotated[str | None, Field(max_length=100)]


# This alias deliberately uses the existing sanitized candidate contract. No new
# endpoint exposes the private manifest, artifact digest or hidden case names.
PublicCandidate = CandidatePreview
