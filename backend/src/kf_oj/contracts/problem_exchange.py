from typing import Annotated, Literal

from pydantic import Field, model_validator

from kf_oj.contracts.judging import Identifier, Label, WireModel
from kf_oj.contracts.judging_v2 import JudgeMode

MAX_EXCHANGE_BYTES = 64 * 1024**2
MAX_EXCHANGE_PROBLEMS = 50
ExchangeFormat = Literal["hoj", "fps", "kf"]
ExportFormat = Literal["hoj", "fps"]
ImportVisibility = Literal["public", "private", "contest_only"]


class ExchangeProblemPreview(WireModel):
    slug: Label
    title: str
    time_limit_ms: int
    memory_limit_bytes: int
    case_count: int
    tags: tuple[str, ...]
    conflict: Literal["existing", "duplicate"] | None
    judge_mode: JudgeMode = Field(
        default=JudgeMode.STANDARD, exclude_if=lambda value: value == JudgeMode.STANDARD
    )


class ExchangePreview(WireModel):
    format: ExchangeFormat
    problems: tuple[ExchangeProblemPreview, ...]
    preview_token: str | None


class ExchangeImportReceipt(WireModel):
    slugs: tuple[Label, ...]


class ExportProblems(WireModel):
    format: ExportFormat
    problem_ids: Annotated[
        tuple[Identifier, ...], Field(min_length=1, max_length=MAX_EXCHANGE_PROBLEMS)
    ]

    @model_validator(mode="after")
    def unique_ids(self):
        if len(set(self.problem_ids)) != len(self.problem_ids):
            raise ValueError("problem IDs must be unique")
        return self
