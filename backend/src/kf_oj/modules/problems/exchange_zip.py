"""HOJ ZIP and the existing single-level KF package. Members are never extracted."""

import json
import re
import tempfile
import time
from collections.abc import Iterable
from typing import Annotated, BinaryIO, Literal
from zipfile import ZIP_DEFLATED, ZipFile

from pydantic import BaseModel, ConfigDict, Field, RootModel

from kf_oj.contracts.judging import MAX_PACKAGE_BYTES, MAX_SOURCE_BYTES, decode_wire
from kf_oj.contracts.judging_v2 import CheckerMemory, CheckerTime, ScoreUnit
from kf_oj.contracts.problem_exchange import MAX_EXCHANGE_BYTES, MAX_EXCHANGE_PROBLEMS
from kf_oj.contracts.problem_io import ProblemIO
from kf_oj.infra.artifacts.archive_reader import (
    MAX_PROBLEM_ARCHIVE_FILES,
    ArchiveError,
    ArchiveReader,
)
from kf_oj.modules.problems.exchange_format import (
    CASE_FILE_BYTES,
    LANGUAGES,
    MAX_CASES,
    MAX_SAMPLES,
    PROBLEM_BYTES,
    TEXT_BYTES,
    ExchangeError,
    ExchangeProblem,
    combine_statement,
    display_budget,
    split_statement,
)
from kf_oj.modules.problems.import_format import ProblemImport
from kf_oj.modules.problems.test_files import pair_names
from kf_oj.modules.problems.web_format import decode_web_declaration

MANIFEST = re.compile(r"problem_[a-zA-Z0-9][a-zA-Z0-9_.-]{0,119}\.json")
EXAMPLE = re.compile(r"\s*<input>(.*?)</input>\s*<output>(.*?)</output>", re.S)
HOJ_MANIFEST_BYTES = TEXT_BYTES + 6 * (5 * MAX_SOURCE_BYTES + 64 * 1024)
HOJ_LANGUAGES = {name: language for language, name in LANGUAGES.items()}


class HOJProblem(BaseModel):
    model_config = ConfigDict(strict=True)
    problemId: str
    title: str
    description: str
    timeLimit: int
    memoryLimit: int
    input: str | None = None
    output: str | None = None
    hint: str | None = None
    source: str | None = None
    examples: str | None = None
    isFileIO: bool = False
    ioReadFileName: str | None = None
    ioWriteFileName: str | None = None
    type: Literal[0, 1] = 0
    judgeMode: str | None = None
    judgeCaseMode: str | None = None
    isRemote: bool = False
    spjCode: str | None = None
    spjLanguage: str | None = None
    checkerScoreUnit: ScoreUnit | None = None
    checkerTimeLimitMs: CheckerTime | None = None
    checkerMemoryLimitMb: CheckerMemory | None = None
    userExtraFile: str | dict[str, str] | None = None
    judgeExtraFile: str | dict[str, str] | None = None


class HOJCase(BaseModel):
    input: str
    output: str
    score: Annotated[int, Field(strict=True, ge=1, le=10000)] | None = None


class HOJTemplate(BaseModel):
    language: str
    code: str


class HOJManifest(BaseModel):
    problem: HOJProblem
    tags: Annotated[list[str], Field(max_length=16)] = []
    samples: Annotated[list[HOJCase], Field(max_length=MAX_CASES)] = []
    languages: Annotated[list[str], Field(max_length=32)] = []
    judgeMode: str | None = None
    judgeCaseMode: str | None = None
    userExtraFile: dict[str, str] | None = None
    judgeExtraFile: dict[str, str] | None = None
    codeTemplates: Annotated[list[HOJTemplate], Field(max_length=32)] | dict[str, str] = []


def _public_examples(value: str):
    cursor = 0
    examples = []
    for match in EXAMPLE.finditer(value):
        if match.start() != cursor or len(examples) == MAX_SAMPLES:
            raise ExchangeError("problem exchange fields invalid")
        examples.append(tuple(text.encode() for text in match.groups()))
        cursor = match.end()
    if value[cursor:].strip():
        raise ExchangeError("problem exchange fields invalid")
    return tuple(examples)


def _extra_files(outer, inner):
    if inner is not None and isinstance(inner, str):
        inner = decode_wire(RootModel[dict[str, str]], inner.encode()).root
    if outer is not None and inner is not None and outer != inner:
        raise ExchangeError("problem exchange extra file declarations conflict")
    return outer if outer is not None else inner or {}


def _templates(declaration):
    pairs = (
        declaration.items()
        if isinstance(declaration, dict)
        else ((item.language, item.code) for item in declaration)
    )
    templates = {}
    for name, code in pairs:
        language = HOJ_LANGUAGES.get(name, name)
        if language in LANGUAGES:
            if language in templates:
                raise ExchangeError("problem exchange code templates conflict")
            templates[language] = code
    return templates


def _hoj_problem(reader, name, sizes):
    package = decode_wire(
        HOJManifest, reader.read(name, HOJ_MANIFEST_BYTES), max_bytes=HOJ_MANIFEST_BYTES
    )
    data = package.problem
    checker = data.spjCode if data.spjCode and data.spjCode.strip() else None
    if checker and data.checkerScoreUnit is None:
        raise ExchangeError("Specify problem.checkerScoreUnit as ratio or percent")
    declared_modes = {
        mode for mode in (package.judgeMode, data.judgeMode) if mode not in (None, "default")
    }
    case_modes = {mode for mode in (package.judgeCaseMode, data.judgeCaseMode) if mode is not None}
    if (
        data.isRemote
        or len(declared_modes) > 1
        or not declared_modes.issubset({"spj", "interactive"} if checker else set())
        or len(case_modes) > 1
        or not case_modes.issubset({"default", "ergodic_without_error"})
        or (checker and data.spjLanguage not in (None, "", "C++", "CPP", "C++20", "cpp20"))
    ):
        raise ExchangeError("problem exchange judging mode unsupported")
    directory = name.removesuffix(".json") + "/"
    files = {
        path.removeprefix(directory): size
        for path, size in sizes.items()
        if path.startswith(directory) and path not in (directory, directory + "info")
    }
    if directory in sizes:
        reader.read(directory, 0)
    if directory + "info" in sizes:
        # HOJ includes its generated judge cache beside the actual case files.
        reader.read(directory + "info", TEXT_BYTES)
    if (
        not 2 <= len(files) <= 2 * MAX_CASES
        or sum(files.values()) > PROBLEM_BYTES
        or any(size > CASE_FILE_BYTES for size in files.values())
    ):
        raise ExchangeError("problem exchange size limit")
    # Use the upstream ordering when samples declare the hidden pairs, including OI scores.
    declared = [(row.input, row.output) for row in package.samples]
    if declared:
        names = [file for pair in declared for file in pair]
        if (
            len(set(names)) != len(names)
            or set(names) != files.keys()
            or any(
                not i.lower().endswith(".in") or not o.lower().endswith((".out", ".ans"))
                for i, o in declared
            )
        ):
            raise ExchangeError("problem exchange cases invalid")
    else:
        # Standard HOJ pairs share a basename, with numbered cases ordered numerically.
        declared = pair_names(files, file_limit=CASE_FILE_BYTES, total_limit=PROBLEM_BYTES)
    points = None
    if data.type == 1:
        points = tuple(case.score for case in package.samples)
    return ExchangeProblem(
        slug=data.problemId.strip().lower(),
        title=data.title.strip(),
        statement=combine_statement(
            data.description, input=data.input or "", output=data.output or "", hint=data.hint or ""
        ),
        time_limit_ms=data.timeLimit,
        memory_limit_bytes=data.memoryLimit * 1024**2,
        cases=tuple(
            (
                reader.read(directory + i, CASE_FILE_BYTES),
                reader.read(directory + o, CASE_FILE_BYTES),
            )
            for i, o in declared
        ),
        samples=_public_examples(data.examples or ""),
        source=data.source.strip() or None if data.source else None,
        tags=tuple(dict.fromkeys(tag.strip() for tag in package.tags if tag.strip())),
        io=ProblemIO(
            io_mode="file" if data.isFileIO else "stdio",
            input_file=data.ioReadFileName if data.isFileIO else None,
            output_file=data.ioWriteFileName if data.isFileIO else None,
        ),
        languages=tuple(key for key, value in LANGUAGES.items() if value in package.languages)
        if package.languages
        else None,
        oi_points=points,
        case_names=tuple(declared),
        judge_mode=next(iter(declared_modes), "spj" if checker else "standard"),
        judge_case_mode="fail_fast" if "ergodic_without_error" in case_modes else "all",
        user_extra_files=_extra_files(package.userExtraFile, data.userExtraFile),
        judge_extra_files=_extra_files(package.judgeExtraFile, data.judgeExtraFile),
        code_templates=_templates(package.codeTemplates),
        checker_source=checker,
        checker_score_unit=data.checkerScoreUnit,
        checker_time_limit_ms=data.checkerTimeLimitMs if checker else None,
        checker_memory_limit_mb=data.checkerMemoryLimitMb if checker else None,
    )


def _kf_problem(reader):
    declared = decode_web_declaration(reader.read("problem.json", TEXT_BYTES))
    if {m.name for m in reader.members} != declared.members:
        raise ExchangeError("problem exchange package invalid")
    manifest = declared.manifest
    statement = reader.read(manifest.statement_file, TEXT_BYTES).decode()
    files = {}
    for name in declared.members - {"problem.json", manifest.statement_file}:
        files[name] = reader.read(name, MAX_PACKAGE_BYTES)
    limits = (
        (manifest.run_limits,)
        if isinstance(manifest, ProblemImport)
        else tuple(config.run_limits for config in manifest.language_configurations)
    )
    time_limit, memory_limit = display_budget(limits)
    return ExchangeProblem(
        slug=manifest.slug,
        title=manifest.title,
        statement=statement,
        time_limit_ms=time_limit,
        memory_limit_bytes=memory_limit,
        cases=tuple((files[c.input_file], files[c.expected_file]) for c in manifest.cases),
        samples=tuple((files[s.input_file], files[s.output_file]) for s in manifest.samples),
        manifest=manifest,
        oi_points=manifest.oi_case_points,
        case_names=tuple((c.input_file, c.expected_file) for c in manifest.cases),
    )


def read_zip(payload: bytes):
    try:
        with tempfile.NamedTemporaryFile() as file:
            file.write(payload)
            file.flush()
            deadline = time.monotonic() + 10
            reader = ArchiveReader(
                file.fileno(), len(payload), deadline=deadline, problem_directories=True
            )
            sizes = {member.name: member.bytes for member in reader.members}
            if "problem.json" in sizes:
                # The original KF parser still applies its strict flat ZIP rules.
                reader = ArchiveReader(file.fileno(), len(payload), deadline=deadline)
                return "kf", (_kf_problem(reader),)
            manifests = sorted(name for name in sizes if MANIFEST.fullmatch(name))
            directories = {name.removesuffix(".json") for name in manifests}
            if not 1 <= len(manifests) <= MAX_EXCHANGE_PROBLEMS or any(
                name not in manifests
                and ("/" not in name or name.partition("/")[0] not in directories)
                for name in sizes
            ):
                raise ExchangeError("problem exchange package invalid")
            return "hoj", tuple(_hoj_problem(reader, name, sizes) for name in manifests)
    except ArchiveError:
        raise ExchangeError("problem exchange ZIP unsafe or invalid") from None


def _example_text(raw: bytes) -> str:
    try:
        text = raw.decode()
    except UnicodeError:
        raise ExchangeError("problem exchange requires text samples") from None
    if "</input>" in text or "</output>" in text:
        raise ExchangeError("problem exchange HOJ sample contains reserved markup")
    return text


def write_hoj(file: BinaryIO, problems: Iterable[ExchangeProblem]):
    total, entries = 0, 0
    with ZipFile(file, "w", ZIP_DEFLATED, allowZip64=False) as archive:
        for item in problems:
            judge_mode = (
                item.checker_settings().judge_mode.value
                if item.checker_source is not None
                else "default"
            )
            directory = f"problem_{item.slug}"
            samples = [
                {"input": f"{n}.in", "output": f"{n}.out"} for n in range(1, len(item.cases) + 1)
            ]
            if item.oi_points is not None:
                for case, score in zip(samples, item.oi_points, strict=True):
                    case["score"] = score
            metadata = {
                "judgeMode": judge_mode,
                "tags": item.tags,
                "languages": [LANGUAGES[language] for language in item.languages or ()],
                "samples": samples,
                "codeTemplates": [
                    {"language": LANGUAGES[language], "code": code}
                    for language, code in item.code_templates.items()
                ],
                "problem": {
                    "problemId": item.slug,
                    "title": item.title,
                    **split_statement(item.statement),
                    "examples": "".join(
                        f"<input>{_example_text(i)}</input><output>{_example_text(o)}</output>"
                        for i, o in item.samples
                    ),
                    "source": item.source or "",
                    "timeLimit": item.time_limit_ms,
                    "memoryLimit": (item.memory_limit_bytes + 1024**2 - 1) // 1024**2,
                    "type": int(item.oi_points is not None),
                    "ioScore": sum(item.oi_points) if item.oi_points else 100,
                    "auth": {"public": 1, "hidden": 2, "contest_only": 3}[item.visibility],
                    "judgeMode": judge_mode,
                    "judgeCaseMode": (
                        "ergodic_without_error"
                        if item.judge_case_mode == "fail_fast"
                        else "default"
                    ),
                    "isRemote": False,
                    "isUploadCase": True,
                    "isRemoveEndBlank": False,
                    "openCaseResult": False,
                    "difficulty": 0,
                    "codeShare": False,
                    "isFileIO": item.io.io_mode == "file",
                    "ioReadFileName": item.io.input_file,
                    "ioWriteFileName": item.io.output_file,
                },
            }
            if item.user_extra_files:
                metadata["userExtraFile"] = item.user_extra_files
            if item.judge_extra_files:
                metadata["judgeExtraFile"] = item.judge_extra_files
            if item.checker_source is not None:
                metadata["problem"].update(
                    spjCode=item.checker_source,
                    spjLanguage="C++",
                    checkerScoreUnit=item.checker_score_unit,
                    checkerTimeLimitMs=item.checker_time_limit_ms,
                    checkerMemoryLimitMb=item.checker_memory_limit_mb,
                )
            declaration = json.dumps(metadata, ensure_ascii=False, separators=(",", ":")).encode()
            total += len(declaration) + sum(len(blob) for pair in item.cases for blob in pair)
            entries += 1 + 2 * len(samples)
            if (
                len(declaration) > HOJ_MANIFEST_BYTES
                or total > MAX_EXCHANGE_BYTES
                or entries > MAX_PROBLEM_ARCHIVE_FILES
            ):
                raise ExchangeError("problem exchange size limit")
            archive.writestr(directory + ".json", declaration)
            for case, (input_data, output_data) in zip(samples, item.cases, strict=True):
                archive.writestr(directory + "/" + case["input"], input_data)
                archive.writestr(directory + "/" + case["output"], output_data)
            if file.tell() > MAX_EXCHANGE_BYTES:
                raise ExchangeError("problem exchange size limit")
    if file.tell() > MAX_EXCHANGE_BYTES:
        raise ExchangeError("problem exchange size limit")
