"""Shared data and limits for the administrator problem exchange formats."""

import re
from dataclasses import dataclass, field

from pydantic import TypeAdapter

from kf_oj.contracts.judging import MAX_SOURCE_BYTES, Label
from kf_oj.contracts.judging_v2 import (
    CheckerMemory,
    CheckerTime,
    CodeTemplates,
    ExtraFiles,
    JudgeCaseMode,
    JudgeMode,
    Language,
    ScoreUnit,
)
from kf_oj.contracts.problem_io import ProblemIO
from kf_oj.contracts.problem_learning import LearningMetadataUpdate
from kf_oj.contracts.problem_maintenance import AuthoringFields, ProblemSource
from kf_oj.modules.problems.import_format import OICasePoints, ProblemImport, ProblemImportV2

TEXT_BYTES = 256 * 1024
SAMPLE_BYTES = 65536
CASE_FILE_BYTES = 8 * 1024**2
PROBLEM_BYTES = 32 * 1024**2
MAX_CASES = 256
MAX_SAMPLES = 10
LANGUAGES = {
    Language.C17: "C",
    Language.CPP20: "C++",
    Language.PYTHON313: "Python3",
    Language.JAVA21: "Java",
}
HEADINGS = {"input": "Input", "output": "Output", "hint": "Hint"}
SECTION = re.compile(r"\n\n## (Input|Output|Hint)\n\n")
type Pair = tuple[bytes, bytes]
type KFManifest = ProblemImport | ProblemImportV2


class ExchangeError(ValueError):
    """A fixed administrator-facing failure without private paths or raw input."""


@dataclass(frozen=True)
class ExchangeProblem:
    slug: str
    title: str
    statement: str
    time_limit_ms: int
    memory_limit_bytes: int
    cases: tuple[Pair, ...]
    samples: tuple[Pair, ...] = ()
    source: str | None = None
    tags: tuple[str, ...] = ()
    io: ProblemIO = field(default_factory=ProblemIO)
    languages: tuple[Language, ...] | None = None
    oi_points: tuple[int, ...] | None = None
    visibility: str = "hidden"
    manifest: KFManifest | None = None
    case_names: tuple[tuple[str, str], ...] = ()
    checker_source: str | None = field(default=None, repr=False)
    checker_score_unit: ScoreUnit | None = None
    checker_time_limit_ms: CheckerTime | None = None
    checker_memory_limit_mb: CheckerMemory | None = None

    judge_mode: JudgeMode | None = None
    judge_case_mode: JudgeCaseMode = JudgeCaseMode.ALL
    user_extra_files: ExtraFiles = field(default_factory=dict, repr=False)
    judge_extra_files: ExtraFiles = field(default_factory=dict, repr=False)
    code_templates: CodeTemplates = field(default_factory=dict, repr=False)

    def checker_settings(self) -> AuthoringFields:
        return AuthoringFields(
            io_mode=self.io.io_mode,
            input_file=self.io.input_file,
            output_file=self.io.output_file,
            judge_mode=self.judge_mode
            or ("spj" if self.checker_source is not None else "standard"),
            judge_case_mode=self.judge_case_mode,
            user_extra_files=self.user_extra_files,
            judge_extra_files=self.judge_extra_files,
            code_templates=self.code_templates,
            checker_language="cpp20" if self.checker_source is not None else None,
            checker_source=self.checker_source,
            checker_score_unit=self.checker_score_unit,
            checker_time_limit_ms=self.checker_time_limit_ms,
            checker_memory_limit_mb=self.checker_memory_limit_mb,
        )

    def __post_init__(self):
        TypeAdapter(Label).validate_python(self.slug)
        TypeAdapter(ProblemSource | None).validate_python(self.source)
        LearningMetadataUpdate(tags=self.tags, difficulty=None)
        self.checker_settings()
        if self.checker_source is not None and (
            not self.checker_source.strip() or len(self.checker_source.encode()) > MAX_SOURCE_BYTES
        ):
            raise ExchangeError("problem exchange checker source invalid")
        if (
            not 1 <= len(self.title.strip()) <= 160
            or not self.statement.strip()
            or "\x00" in self.title + self.statement
            or len(self.statement.encode()) > TEXT_BYTES
            or not 1 <= self.time_limit_ms <= 60000
            or not 1 <= self.memory_limit_bytes <= 2048 * 1024**2
            or not 1 <= len(self.cases) <= MAX_CASES
            or len(self.samples) > MAX_SAMPLES
        ):
            raise ExchangeError("problem exchange fields invalid")
        if any(len(blob) > SAMPLE_BYTES for pair in self.samples for blob in pair):
            raise ExchangeError("problem exchange size limit")
        # KF retains the existing Web package and judge budget limits.
        if self.manifest is None and (
            any(len(blob) > CASE_FILE_BYTES for pair in self.cases for blob in pair)
            or sum(len(blob) for pair in self.cases for blob in pair) > PROBLEM_BYTES
        ):
            raise ExchangeError("problem exchange size limit")
        if self.oi_points is not None:
            TypeAdapter(OICasePoints).validate_python(self.oi_points)
            if len(self.oi_points) != len(self.cases):
                raise ExchangeError("problem exchange cases invalid")


def combine_statement(description: str, **sections: str) -> str:
    result = description.strip()
    for name, heading in HEADINGS.items():
        if content := sections.get(name, "").strip():
            result += f"\n\n## {heading}\n\n{content}"
    return result


def split_statement(statement: str) -> dict[str, str]:
    description, *sections = SECTION.split(statement)
    values = {"description": description, "input": "", "output": "", "hint": ""}
    for heading, content in zip(sections[::2], sections[1::2], strict=True):
        name = heading.lower()
        if values[name]:
            values[name] += f"\n\n## {heading}\n\n{content}"
        else:
            values[name] = content
    return values


def display_budget(run_limits):
    return (
        max((limits.cpu_time_us + 999) // 1000 for limits in run_limits),
        max(limits.memory_bytes for limits in run_limits),
    )
