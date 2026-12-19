"""Explicit multi-runtime protocol; existing v1 snapshots remain byte-for-byte stable."""

import re
import unicodedata
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BeforeValidator, Field, model_validator

from kf_oj.contracts import judging as v1
from kf_oj.contracts.problem_io import ProblemIO

Version = Annotated[Literal[2], BeforeValidator(v1.integer_version)]
MAX_CLASS_FILES = 256
JVM_NATIVE_RESERVE_BYTES = 160 * v1.MIB
JVM_THREAD_STACK_BYTES = 256 * 1024


class Language(StrEnum):
    C17 = "c17"
    CPP20 = "cpp20"
    PYTHON313 = "python313"
    JAVA21 = "java21"


class PreparationKind(StrEnum):
    COMPILE = "compile"
    SYNTAX_CHECK = "syntax_check"


class ProgramKind(StrEnum):
    NATIVE = "native_executable"
    PYTHON = "python_source"
    JAVA = "java_classes"


class RuntimeIdentity(v1.WireModel):
    """An exact identity matched against trusted configuration, never a host path."""

    toolchain_id: v1.Label
    image_kind: Literal[
        "linux_gnu_cxx_x86_64_v1", "linux_cpython313_x86_64_v1", "linux_openjdk21_x86_64_v1"
    ]
    image_revision: Annotated[int, Field(strict=True, ge=1, le=(1 << 32) - 1)]
    image_digest: v1.Digest
    runtime_version: Annotated[
        str, Field(strict=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}$")
    ]


def runtime_contract(language: Language) -> tuple[str, str, str, ProgramKind, PreparationKind]:
    """Fixed source/profile names. Runtime callers cannot introduce argv or paths."""
    return {
        Language.C17: (
            "main.c",
            "compile_c",
            "native",
            ProgramKind.NATIVE,
            PreparationKind.COMPILE,
        ),
        Language.CPP20: (
            "main.cpp",
            "compile_cpp",
            "native",
            ProgramKind.NATIVE,
            PreparationKind.COMPILE,
        ),
        Language.PYTHON313: (
            "main.py",
            "python_check",
            "python_run",
            ProgramKind.PYTHON,
            PreparationKind.SYNTAX_CHECK,
        ),
        Language.JAVA21: (
            "Main.java",
            "java_compile",
            "java_run",
            ProgramKind.JAVA,
            PreparationKind.COMPILE,
        ),
    }[language]


def validate_runtime(language: Language, identity: RuntimeIdentity) -> None:
    expected = {
        Language.C17: ("gnu-cxx-v1", "linux_gnu_cxx_x86_64_v1"),
        Language.CPP20: ("gnu-cxx-v1", "linux_gnu_cxx_x86_64_v1"),
        Language.PYTHON313: ("cpython313-v1", "linux_cpython313_x86_64_v1"),
        Language.JAVA21: ("openjdk21-v1", "linux_openjdk21_x86_64_v1"),
    }[language]
    if (identity.toolchain_id, identity.image_kind) != expected:
        raise ValueError("runtime family differs from language contract")
    if language == Language.PYTHON313 and identity.runtime_version != "3.13.16":
        raise ValueError("unsupported CPython version")
    if language == Language.JAVA21 and not re.fullmatch(
        r"21\.[0-9]+\.[0-9]+(?:\.[0-9]+)?\+[1-9][0-9]*(?:-LTS)?", identity.runtime_version
    ):
        raise ValueError("JDK version must identify a fixed Java 21 build")


def validate_startup_budget(language: Language, limits: v1.RunLimits, *, preparing: bool) -> None:
    """Admission floors, not multipliers on problem limits; real execution still required."""
    if language == Language.PYTHON313:
        floor = (10_000, 50_000, 32 * v1.MIB, 1, 16)
    elif language == Language.JAVA21:
        floor = (
            (1_000_000, 3_000_000, 384 * v1.MIB, 16, 32)
            if preparing
            else (200_000, 1_000_000, 256 * v1.MIB, 16, 32)
        )
    else:
        return
    actual = (
        limits.cpu_time_us,
        limits.wall_time_us,
        limits.memory_bytes,
        limits.processes,
        limits.open_files,
    )
    if any(value < minimum for value, minimum in zip(actual, floor, strict=True)):
        raise ValueError("budget below runtime startup policy")
    if language == Language.JAVA21:
        jvm_heap_bytes(limits)


def jvm_heap_bytes(limits: v1.RunLimits) -> int:
    """Reserve capped metaspace/code/native and every allowed thread stack inside cgroup."""
    reserve = JVM_NATIVE_RESERVE_BYTES + limits.processes * JVM_THREAD_STACK_BYTES
    heap = (limits.memory_bytes - reserve) // v1.MIB * v1.MIB
    if heap < 32 * v1.MIB or limits.stack_bytes < JVM_THREAD_STACK_BYTES:
        raise ValueError("budget cannot cover JVM heap and explicit non-heap reserve")
    return heap


class LanguageConfiguration(v1.WireModel):
    language: Language
    toolchain: RuntimeIdentity
    compile_limits: v1.RunLimits
    run_limits: v1.RunLimits
    job_wall_time_us: Annotated[int, Field(strict=True, ge=1000, le=v1.MAX_JOB_WALL_US)]

    @model_validator(mode="after")
    def runtime_and_budget(self) -> Self:
        validate_runtime(self.language, self.toolchain)
        validate_startup_budget(self.language, self.compile_limits, preparing=True)
        validate_startup_budget(self.language, self.run_limits, preparing=False)
        if self.compile_limits.wall_time_us + self.run_limits.wall_time_us > self.job_wall_time_us:
            raise ValueError("job deadline cannot cover preparation and execution")
        return self


class JudgeMode(StrEnum):
    STANDARD = "standard"
    SPJ = "spj"
    INTERACTIVE = "interactive"


class JudgeCaseMode(StrEnum):
    ALL = "all"
    FAIL_FAST = "fail_fast"


EXTRA_FILES_BYTES = 32 * 1024
EXTRA_FILES_COUNT = 16
EXTRA_RESERVED_NAMES = {
    "main",
    "main.c",
    "main.cpp",
    "main.py",
    "main.java",
    "a.out",
    "program",
    "checker",
    "checker.cpp",
    "interactor",
    "testlib.h",
    "include",
    "classes",
    "case.in",
    "case.ans",
    "dummy.out",
    "user.out",
}


def validate_extra_files(files: dict[str, str]) -> dict[str, str]:
    names = {name.lower() for name in files}
    if len(names) != len(files) or any(
        ".." in name or name in EXTRA_RESERVED_NAMES or name.endswith(".class") for name in names
    ):
        raise ValueError("extra file name conflicts with a sandbox path")
    if (
        sum(len(name) + len(content.encode()) for name, content in files.items())
        > EXTRA_FILES_BYTES
    ):
        raise ValueError("extra files exceed 32 KiB")
    return files


ExtraFilename = Annotated[str, Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,63}$")]
ExtraFile = Annotated[
    str, Field(max_length=EXTRA_FILES_BYTES, pattern=r"^[^\x00-\x08\x0b\x0c\x0e-\x1f]*$")
]
ExtraFiles = Annotated[
    dict[ExtraFilename, ExtraFile],
    Field(max_length=EXTRA_FILES_COUNT),
    AfterValidator(validate_extra_files),
]
CheckerTime = Annotated[int, Field(strict=True, ge=500, le=20000)]
CheckerMemory = Annotated[int, Field(strict=True, ge=64, le=1024)]
CheckerMessage = Annotated[str, Field(strict=True, max_length=256)]
# Binary64 on the wire, persisted as its round-trip decimal without scale rounding.
ScoreRatio = Annotated[float, Field(strict=True, ge=0, le=1)]
ScoreUnit = Literal["ratio", "percent"]


class Checker(v1.WireModel):
    language: Literal["cpp20"]
    # Only historical versions omit the unit. Keep their canonical manifest unchanged.
    score_unit: ScoreUnit | None = Field(default=None, exclude_if=lambda value: value is None)
    toolchain: RuntimeIdentity
    source: v1.ArtifactReference
    compile_limits: v1.RunLimits
    run_limits: v1.RunLimits

    @model_validator(mode="after")
    def consistent(self) -> Self:
        validate_runtime(Language.CPP20, self.toolchain)
        if not 1 <= self.source.bytes <= v1.MAX_SOURCE_BYTES:
            raise ValueError("checker source size outside policy")
        return self


def checker_configuration(
    source: v1.ArtifactReference,
    toolchain: RuntimeIdentity,
    time_ms: int,
    memory_mb: int,
    score_unit: ScoreUnit | None = "ratio",
) -> Checker:
    compile_limits, run_limits = checker_limits(time_ms, memory_mb)
    return Checker(
        language="cpp20",
        score_unit=score_unit,
        source=source,
        toolchain=toolchain,
        compile_limits=compile_limits,
        run_limits=run_limits,
    )


def checker_limits(time_ms: int, memory_mb: int) -> tuple[v1.RunLimits, v1.RunLimits]:
    return (
        v1.RunLimits(
            cpu_time_us=15_000_000,
            wall_time_us=20_000_000,
            memory_bytes=512 * v1.MIB,
            stack_bytes=16 * v1.MIB,
            processes=32,
            open_files=64,
            stdout_bytes=65_536,
            stderr_bytes=4096,
            file_bytes=16 * v1.MIB,
            workdir_bytes=64 * v1.MIB,
        ),
        v1.RunLimits(
            cpu_time_us=time_ms * 1000,
            wall_time_us=time_ms * 2000,
            memory_bytes=memory_mb * v1.MIB,
            stack_bytes=8 * v1.MIB,
            processes=3,
            open_files=32,
            stdout_bytes=16_384,
            stderr_bytes=4096,
            file_bytes=16 * v1.MIB,
            workdir_bytes=64 * v1.MIB,
        ),
    )


class JobManifest(v1.JobManifest, ProblemIO):
    schema_version: Version
    language: Language
    toolchain: RuntimeIdentity
    judge_mode: JudgeMode = Field(
        default=JudgeMode.STANDARD, exclude_if=lambda value: value == JudgeMode.STANDARD
    )
    judge_case_mode: JudgeCaseMode = Field(
        default=JudgeCaseMode.ALL, exclude_if=lambda value: value == JudgeCaseMode.ALL
    )
    user_extra_files: ExtraFiles = Field(default_factory=dict, exclude_if=lambda value: not value)
    judge_extra_files: ExtraFiles = Field(default_factory=dict, exclude_if=lambda value: not value)
    checker: Checker | None = Field(default=None, exclude_if=lambda value: value is None)
    oi_scoring: v1.StrictBool = Field(default=False, exclude_if=lambda value: not value)

    def package_bytes(self) -> int:
        return (
            super().package_bytes()
            + (self.checker.source.bytes if self.checker else 0)
            + sum(
                len(name) + len(content.encode())
                for files in (self.user_extra_files, self.judge_extra_files)
                for name, content in files.items()
            )
        )

    def validate_staging(self) -> None:
        extras = [len(data.encode()) for data in self.user_extra_files.values()]
        self.compile_limits.validate_stage(self.source.bytes, *extras)
        # Reserve one executable file. Python stages the source itself.
        program = (
            self.source.bytes
            if self.language == Language.PYTHON313
            else min(self.compile_limits.file_bytes, self.run_limits.file_bytes)
        )
        interactive = self.judge_mode == JudgeMode.INTERACTIVE
        for case in self.cases:
            self.run_limits.validate_stage(program, 0 if interactive else case.input.bytes, *extras)
        if self.checker:
            checker = self.checker
            extras = [len(data.encode()) for data in self.judge_extra_files.values()]
            # Reserve a source-sized slot for the pinned testlib header.
            checker.compile_limits.validate_stage(
                checker.source.bytes, v1.MAX_SOURCE_BYTES, *extras
            )
            binary = min(checker.compile_limits.file_bytes, checker.run_limits.file_bytes)
            for case in self.cases:
                checker.run_limits.validate_stage(
                    binary,
                    case.input.bytes,
                    case.expected.bytes,
                    0 if interactive else self.run_limits.stdout_bytes,
                    *extras,
                )

    def expected_byte_limit(self) -> int:
        return self.checker.run_limits.file_bytes if self.checker else super().expected_byte_limit()

    @model_validator(mode="after")
    def runtime_and_budget(self) -> Self:
        validate_runtime(self.language, self.toolchain)
        validate_startup_budget(self.language, self.compile_limits, preparing=True)
        validate_startup_budget(self.language, self.run_limits, preparing=False)
        if (self.judge_mode == JudgeMode.STANDARD) != (self.checker is None):
            raise ValueError("checker configuration must match judging mode")
        if (self.judge_mode == JudgeMode.INTERACTIVE and self.io_mode != "stdio") or (
            self.judge_mode == JudgeMode.SPJ and self.self_test
        ):
            raise ValueError("invalid judging mode for this execution")
        io_files = {file.lower() for file in (self.input_file, self.output_file) if file}
        if io_files.intersection(name.lower() for name in self.user_extra_files):
            raise ValueError("extra file conflicts with an IO filename")
        if self.oi_scoring and self.checker is None:
            raise ValueError("checker scoring requires a checker")
        if self.checker is not None:
            if self.run_limits.stdout_bytes > self.checker.run_limits.file_bytes or any(
                case.input.bytes > self.checker.run_limits.file_bytes for case in self.cases
            ):
                raise ValueError("case data exceeds checker file budget")
            required = (
                self.compile_limits.wall_time_us
                + self.checker.compile_limits.wall_time_us
                + len(self.cases)
                * (self.run_limits.wall_time_us + self.checker.run_limits.wall_time_us)
            )
            if required > self.job_wall_time_us:
                raise ValueError("job deadline cannot cover checker execution")
        return self


def validate_code_templates(templates: dict[Language, str]) -> dict[Language, str]:
    if any(len(code.encode()) > v1.MAX_SOURCE_BYTES for code in templates.values()):
        raise ValueError("code template exceeds the source byte limit")
    return templates


CodeTemplate = Annotated[str, Field(max_length=v1.MAX_SOURCE_BYTES, pattern=r"^[^\x00]*$")]
CodeTemplates = Annotated[
    dict[Language, CodeTemplate], Field(max_length=4), AfterValidator(validate_code_templates)
]


class ProgramFile(v1.WireModel):
    path: Annotated[str, Field(strict=True, min_length=1, max_length=128)]
    artifact: v1.ArtifactReference


class CompiledProgram(v1.WireModel):
    """Sealed file identities bound to a particular source, runtime and lease attempt."""

    kind: ProgramKind
    binding: v1.LeaseBinding
    source: v1.ArtifactReference
    toolchain: RuntimeIdentity
    files: Annotated[tuple[ProgramFile, ...], Field(min_length=1, max_length=MAX_CLASS_FILES)]

    @property
    def bytes(self) -> int:
        return sum(file.artifact.bytes for file in self.files)

    @model_validator(mode="after")
    def bounded_files(self) -> Self:
        names = [file.path for file in self.files]
        if names != sorted(set(names)):
            raise ValueError("program files must have unique canonical order")
        if not 1 <= self.source.bytes <= v1.MAX_SOURCE_BYTES:
            raise ValueError("program source outside policy")
        if self.bytes > v1.MAX_PACKAGE_BYTES or any(
            file.artifact.bytes == 0 for file in self.files
        ):
            raise ValueError("program files empty or outside byte policy")
        if self.kind == ProgramKind.NATIVE:
            validate_runtime(Language.C17, self.toolchain)
            if names != ["main"] or self.toolchain.image_kind != "linux_gnu_cxx_x86_64_v1":
                raise ValueError("native program requires its fixed executable and runtime")
        elif self.kind == ProgramKind.PYTHON:
            validate_runtime(Language.PYTHON313, self.toolchain)
            if names != ["main.py"] or self.files[0].artifact != self.source:
                raise ValueError("Python program must be the exact checked source")
        else:
            validate_runtime(Language.JAVA21, self.toolchain)
            if "Main.class" not in names or any(
                not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*\.class", name) for name in names
            ):
                raise ValueError("Java requires a bounded default-package Main class set")
        return self


class CompilationReport(v1.CompilationReport):
    program: CompiledProgram | None


class CaseReport(v1.CaseReport):
    checker_message: CheckerMessage | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    score_ratio: ScoreRatio | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def checker_result(self) -> Self:
        if self.checker_message is not None and (
            len(self.checker_message.encode("utf-8")) > 256
            or any(unicodedata.category(char) == "Cc" for char in self.checker_message)
        ):
            raise ValueError("invalid checker message")
        if self.score_ratio is not None and self.verdict != (
            v1.Verdict.ACCEPTED if self.score_ratio == 1 else v1.Verdict.WRONG_ANSWER
        ):
            raise ValueError("checker score and verdict disagree")
        return self


class JudgementReport(v1.JudgementReport):
    schema_version: Version
    compilation: CompilationReport
    cases: Annotated[tuple[CaseReport, ...], Field(max_length=v1.MAX_CASES)]

    @model_validator(mode="after")
    def program_attempt(self) -> Self:
        if (
            self.compilation.program is not None
            and self.compilation.program.binding != self.binding
        ):
            raise ValueError("program belongs to another attempt")
        return self

    def validate_for_manifest(self, manifest: JobManifest, digest: str) -> None:
        self.validate_manifest_binding(manifest, digest)
        if (
            manifest.judge_mode != JudgeMode.INTERACTIVE
            and self.self_test_output is not None
            and self.self_test_output.has_transcript()
        ):
            raise ValueError("transcript requires an interactive self-test")
        if manifest.judge_case_mode == JudgeCaseMode.FAIL_FAST:
            if any(case.verdict != v1.Verdict.ACCEPTED for case in self.cases[:-1]):
                raise ValueError("fail-fast judgement continued after a failed testcase")
            if self.verdict == v1.Verdict.ACCEPTED and len(self.cases) != len(manifest.cases):
                raise ValueError("incomplete accepted judgement")
        else:
            self.validate_case_count(manifest)
        if any(
            (case.checker_message is not None and manifest.checker is None)
            or (case.score_ratio is not None and not manifest.oi_scoring)
            for case in self.cases
        ):
            raise ValueError("checker result differs from authorized mode")
        program = self.compilation.program
        if program is not None and (
            program.source != manifest.source
            or program.toolchain != manifest.toolchain
            or program.kind != runtime_contract(manifest.language)[3]
        ):
            raise ValueError("program differs from authorized source or runtime")


class LeaseGrant(v1.LeaseGrant):
    schema_version: Version


class StageReport(v1.StageReport):
    schema_version: Version
    preparation_kind: PreparationKind

    def validate_for_manifest(self, manifest: JobManifest) -> None:
        if self.binding.evaluation_id != manifest.evaluation_id or (
            self.preparation_kind != runtime_contract(manifest.language)[4]
        ):
            raise ValueError("stage differs from authorized language preparation")


class StoppedReport(v1.StoppedReport):
    schema_version: Version


class RuntimeCapability(v1.WireModel):
    language: Language
    toolchain: RuntimeIdentity
    compile_ceiling: v1.RunLimits
    run_ceiling: v1.RunLimits

    @model_validator(mode="after")
    def runtime_and_budget(self) -> Self:
        validate_runtime(self.language, self.toolchain)
        validate_startup_budget(self.language, self.compile_ceiling, preparing=True)
        validate_startup_budget(self.language, self.run_ceiling, preparing=False)
        return self


class AdmissionPolicy(v1.WireModel):
    schema_version: Version
    max_concurrent_jobs: Annotated[int, Field(strict=True, ge=1, le=64)] = 1
    prefetch: Annotated[int, Field(strict=True, ge=1, le=64)] = 1
    max_retries: Annotated[int, Field(strict=True, ge=0, le=4)] = 2
    max_job_wall_time_us: Annotated[int, Field(strict=True, ge=1000, le=v1.MAX_JOB_WALL_US)]
    max_package_bytes: Annotated[int, Field(strict=True, ge=1, le=v1.MAX_PACKAGE_BYTES)]
    capabilities: Annotated[tuple[RuntimeCapability, ...], Field(min_length=1, max_length=4)]
    checker_modes: Annotated[tuple[Literal["spj", "interactive"], ...], Field(max_length=2)] = (
        Field(default=(), exclude_if=lambda value: not value)
    )

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if self.prefetch > self.max_concurrent_jobs:
            raise ValueError("prefetch exceeds available job slots")
        if len({cap.language for cap in self.capabilities}) != len(self.capabilities):
            raise ValueError("duplicate language capability")
        if len(set(self.checker_modes)) != len(self.checker_modes):
            raise ValueError("duplicate checker mode")
        return self

    def admit(self, manifest: JobManifest, attempt_number: int) -> None:
        # Revalidate constructed/copied values as well as transport-decoded models.
        manifest = JobManifest.model_validate(manifest.model_dump(mode="json"))
        AdmissionPolicy.model_validate(self.model_dump(mode="json"))
        if type(attempt_number) is not int or not 1 <= attempt_number <= self.max_retries + 1:
            raise ValueError("attempt retry budget exhausted")
        cap = next((cap for cap in self.capabilities if cap.language == manifest.language), None)
        if cap is None or (
            cap.toolchain != manifest.toolchain
            or not manifest.compile_limits.fits(cap.compile_ceiling)
            or not manifest.run_limits.fits(cap.run_ceiling)
            or manifest.job_wall_time_us > self.max_job_wall_time_us
            or manifest.package_bytes() > self.max_package_bytes
        ):
            raise ValueError("job exceeds trusted runtime capability or budget")
        if manifest.checker is not None:
            checker = manifest.checker
            cpp = next((c for c in self.capabilities if c.language == Language.CPP20), None)
            if (
                manifest.judge_mode not in self.checker_modes
                or cpp is None
                or cpp.toolchain != checker.toolchain
                or not checker.compile_limits.fits(cpp.compile_ceiling)
                or not checker.run_limits.fits(cpp.run_ceiling)
            ):
                raise ValueError("checker exceeds trusted runtime capability or budget")


class AdmissionRegistry(v1.WireModel):
    """Explicit operator opt-in for both protocol generations; no silent conversion."""

    schema_version: Version
    legacy: v1.AdmissionPolicy | None
    multi_runtime: AdmissionPolicy | None

    @model_validator(mode="after")
    def at_least_one_protocol(self) -> Self:
        if self.legacy is None and self.multi_runtime is None:
            raise ValueError("node must advertise at least one explicit protocol capability")
        if self.legacy is not None and self.multi_runtime is not None:
            for field in ("max_concurrent_jobs", "prefetch", "max_retries"):
                if getattr(self.legacy, field) != getattr(self.multi_runtime, field):
                    raise ValueError("protocol policies disagree on node capacity or retries")
        return self

    def admit(self, manifest: v1.JobManifest | JobManifest, attempt_number: int) -> None:
        AdmissionRegistry.model_validate(self.model_dump(mode="json"))
        policy = self.legacy if manifest.schema_version == 1 else self.multi_runtime
        admit_manifest(policy, manifest, attempt_number)


NodeAdmission = v1.AdmissionPolicy | AdmissionPolicy | AdmissionRegistry


def admit_manifest(
    policy: NodeAdmission | None, manifest: v1.JobManifest | JobManifest, attempt_number: int
) -> None:
    if type(manifest) not in (v1.JobManifest, JobManifest):
        raise ValueError("unsupported manifest model")
    # Copied/constructed values must pass the original strict protocol validators too.
    manifest = type(manifest).model_validate(manifest.model_dump(mode="json"))
    if isinstance(policy, AdmissionRegistry):
        policy.admit(manifest, attempt_number)
    elif manifest.schema_version == 1 and type(policy) is v1.AdmissionPolicy:
        v1.AdmissionPolicy.model_validate(policy.model_dump(mode="json")).admit(
            manifest, attempt_number
        )
    elif manifest.schema_version == 2 and type(policy) is AdmissionPolicy:
        policy.admit(manifest, attempt_number)
    else:
        raise ValueError("node does not advertise this manifest protocol")


WIRE_MODELS = {
    "judge-manifest": JobManifest,
    "judge-lease": LeaseGrant,
    "judge-stage": StageReport,
    "judge-result": JudgementReport,
    "judge-admission": AdmissionPolicy,
    "judge-stopped": StoppedReport,
    "judge-registry": AdmissionRegistry,
}
