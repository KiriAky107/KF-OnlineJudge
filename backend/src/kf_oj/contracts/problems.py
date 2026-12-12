from typing import Annotated, Literal

from pydantic import Field

from kf_oj.contracts.difficulty import DifficultyLevel
from kf_oj.contracts.judging import Identifier, Label, RunLimits, Verdict, WireModel
from kf_oj.contracts.judging_v2 import (
    CodeTemplates,
    JudgeMode,
    Language,
    PreparationKind,
    runtime_contract,
)
from kf_oj.contracts.problem_io import IOMode, ProblemIO


class PublicSample(WireModel):
    encoding: Literal["base64"] = "base64"
    input: Annotated[str, Field(max_length=87384)]
    output: Annotated[str, Field(max_length=87384)]


class ProblemSummary(WireModel):
    id: Identifier
    slug: Label
    version_id: Identifier
    revision: int
    title: str
    languages: tuple[Language, ...]


ProblemDifficulty = Literal["easy", "medium", "hard"]


SolveStatus = Literal["solved", "attempted", "unsolved"]


class CatalogProblem(ProblemSummary):
    solve_status: SolveStatus | None = Field(default=None, exclude_if=lambda value: value is None)
    difficulty_level: DifficultyLevel | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    difficulty: ProblemDifficulty | None = None
    tags: tuple[str, ...] = ()
    accepted_submissions: Annotated[int, Field(ge=0)] = 0
    judged_submissions: Annotated[int, Field(ge=0)] = 0
    total_submissions: Annotated[int, Field(ge=0)] = 0
    verdict_counts: dict[Verdict, Annotated[int, Field(ge=0)]] = Field(default_factory=dict)


class PublicLanguageConfiguration(WireModel):
    language: Language
    runtime_version: str
    source_name: str
    entrypoint: str
    preparation_kind: PreparationKind
    compile_limits: RunLimits
    run_limits: RunLimits
    job_wall_time_us: int

    @classmethod
    def from_configuration(cls, configuration):
        source, _, _, _, preparation = runtime_contract(configuration.language)
        return cls(
            language=configuration.language,
            runtime_version=configuration.toolchain.runtime_version,
            source_name=source,
            entrypoint="Main" if configuration.language == Language.JAVA21 else source,
            preparation_kind=preparation,
            compile_limits=configuration.compile_limits,
            run_limits=configuration.run_limits,
            job_wall_time_us=configuration.job_wall_time_us,
        )


class ProblemDetail(ProblemSummary, ProblemIO):
    is_active_version: bool
    io_mode: IOMode = "stdio"
    judge_mode: JudgeMode = Field(
        default=JudgeMode.STANDARD, exclude_if=lambda v: v == JudgeMode.STANDARD
    )
    difficulty_level: DifficultyLevel | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    code_templates: CodeTemplates = Field(default_factory=dict)
    statement: str
    source: Annotated[str, Field(max_length=160)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    samples: tuple[PublicSample, ...]
    run_limits: RunLimits | None
    language_configurations: tuple[PublicLanguageConfiguration, ...] = ()
    execution_available: bool | None = None


class ProblemPage(WireModel):
    items: tuple[CatalogProblem, ...]
    next_after: Label | None


class CatalogOverview(WireModel):
    problem_count: int
    tag_counts: dict[str, int]
    latest: tuple[CatalogProblem, ...]
