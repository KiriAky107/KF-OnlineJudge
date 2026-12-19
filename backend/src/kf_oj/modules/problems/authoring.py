"""Build an authored version from administrator test data and the configured node policy."""

from dataclasses import replace
from uuid import uuid4

from kf_oj.contracts import judging as v1
from kf_oj.contracts import judging_v2 as v2
from kf_oj.contracts.problem_maintenance import (
    TEST_UPLOAD_BYTES,
    CheckerPolicy,
    ExistingTestCase,
    UploadedTestCase,
)
from kf_oj.modules.problems.models import ProblemVersion
from kf_oj.modules.problems.public import JudgingVersion
from kf_oj.modules.problems.publication import admit_judging_version
from kf_oj.modules.problems.test_files import TestDataError, uploaded_bytes


def configure_languages(version, languages, policy):
    if len(set(languages)) != len(languages):
        raise ValueError("duplicate language")
    legacy = policy.legacy if isinstance(policy, v2.AdmissionRegistry) else policy
    multi = policy.multi_runtime if isinstance(policy, v2.AdmissionRegistry) else policy
    if (
        version.io_mode == "stdio"
        and version.judge_mode == v2.JudgeMode.STANDARD
        and version.judge_case_mode == v2.JudgeCaseMode.ALL
        and not version.user_extra_files
        and not version.judge_extra_files
        and (version.toolchain or not isinstance(multi, v2.AdmissionPolicy))
        and all(lang.value in ("c17", "cpp20") for lang in languages)
    ):
        if version.toolchain:
            return replace(version, languages=tuple(v1.Language(lang.value) for lang in languages))
        if isinstance(legacy, v1.AdmissionPolicy):
            return replace(
                version,
                languages=tuple(v1.Language(lang.value) for lang in languages),
                judging_schema_version=1,
                toolchain=legacy.toolchain,
                compile_limits=legacy.compile_ceiling,
                run_limits=legacy.run_ceiling,
                job_wall_time_us=legacy.max_job_wall_time_us,
            )
    if not isinstance(multi, v2.AdmissionPolicy):
        raise ValueError("multi-runtime policy required")
    existing = {item.language: item for item in version.language_configurations}
    caps = {item.language: item for item in multi.capabilities}
    configs = []
    for lang in languages:
        if lang in existing:
            configs.append(existing[lang])
            continue
        if lang not in caps:
            raise ValueError("language unavailable in configured node policy")
        cap = caps[lang]
        configs.append(
            v2.LanguageConfiguration(
                language=lang,
                toolchain=cap.toolchain,
                compile_limits=version.compile_limits
                if version.toolchain and lang.value in ("c17", "cpp20")
                else cap.compile_ceiling,
                run_limits=version.run_limits
                if version.toolchain and lang.value in ("c17", "cpp20")
                else cap.run_ceiling,
                job_wall_time_us=multi.max_job_wall_time_us,
            )
        )
    return replace(
        version,
        languages=languages,
        judging_schema_version=2,
        language_configurations=tuple(configs),
        toolchain=None,
        compile_limits=None,
        run_limits=None,
        job_wall_time_us=None,
    )


def checker_capability(policy, mode):
    multi = policy.multi_runtime if isinstance(policy, v2.AdmissionRegistry) else policy
    if not isinstance(multi, v2.AdmissionPolicy) or mode not in multi.checker_modes:
        return None
    return next((cap for cap in multi.capabilities if cap.language == v2.Language.CPP20), None)


def checker_policy(cpp) -> CheckerPolicy | None:
    if cpp is None:
        return None
    run = cpp.run_ceiling
    max_time = min(20_000, run.cpu_time_us // 1000, run.wall_time_us // 2000)
    max_memory = min(1024, run.memory_bytes // v1.MIB)
    if max_time < 500 or max_memory < 64:
        return None
    compile_limits, run_limits = v2.checker_limits(max_time, max_memory)
    if not compile_limits.fits(cpp.compile_ceiling) or not run_limits.fits(run):
        return None
    return CheckerPolicy(
        max_time_ms=max_time,
        max_memory_mb=max_memory,
        default_time_ms=min(5000, max_time),
        default_memory_mb=min(256, max_memory),
    )


def configure_judging(version, request, policy, store, blobs):
    version = replace(
        version,
        **{
            name: value
            for name in (
                "judge_case_mode",
                "user_extra_files",
                "judge_extra_files",
                "code_templates",
            )
            if (value := getattr(request, name)) is not None
        },
    )
    io_names = {name.lower() for name in (version.input_file, version.output_file) if name}
    if io_names.intersection(name.lower() for name in version.user_extra_files):
        raise TestDataError("Extra file conflicts with an IO filename.")
    mode = request.judge_mode or version.judge_mode
    if mode == v2.JudgeMode.STANDARD:
        if (
            request.checker_source is not None
            or request.checker_score_unit is not None
            or request.checker_language is not None
            or (
                request.checker_time_limit_ms is not None
                or request.checker_memory_limit_mb is not None
            )
        ):
            raise TestDataError("Standard judging takes no checker configuration.")
        return replace(version, judge_mode=mode, checker=None)
    if mode == v2.JudgeMode.INTERACTIVE and version.io_mode != "stdio":
        raise TestDataError("Interactive judging requires standard IO.")
    cpp = checker_capability(policy, mode)
    limits = checker_policy(cpp)
    if limits is None:
        raise TestDataError("This judging mode is unavailable in the configured node policy.")
    previous = version.checker
    score_unit = request.checker_score_unit or (previous.score_unit if previous else "ratio")
    if score_unit is None:
        raise TestDataError("Confirm the legacy checker's score unit before publishing.")
    if request.checker_source is not None:
        raw = request.checker_source.encode("utf-8")
        if not raw.strip() or len(raw) > v1.MAX_SOURCE_BYTES or b"\0" in raw:
            raise TestDataError("Checker source is empty or exceeds its byte limit.")
        source = store.reference(raw)
        blobs[source.digest] = (raw, source)
    elif previous is not None:
        source = previous.source
    else:
        raise TestDataError("Provide C++20 checker source.")
    checker = v2.checker_configuration(
        source,
        cpp.toolchain,
        request.checker_time_limit_ms
        or (previous.run_limits.cpu_time_us // 1000 if previous else limits.default_time_ms),
        request.checker_memory_limit_mb
        or (previous.run_limits.memory_bytes // v1.MIB if previous else limits.default_memory_mb),
        score_unit,
    )
    if not checker.compile_limits.fits(cpp.compile_ceiling) or not checker.run_limits.fits(
        cpp.run_ceiling
    ):
        raise TestDataError("Checker limits exceed the configured C++20 policy.")
    return replace(version, judge_mode=mode, checker=checker)


def configure_run_limits(version, request, policy):
    return configure_run_budget(
        version,
        None if request.time_limit_ms is None else request.time_limit_ms * 1000,
        None if request.memory_limit_mb is None else request.memory_limit_mb * 1024**2,
        policy,
    )


def configure_run_budget(version, cpu_us, memory_bytes, policy):
    def limits(run):
        cpu = run.cpu_time_us if cpu_us is None else cpu_us
        memory = run.memory_bytes if memory_bytes is None else memory_bytes
        return v1.RunLimits.model_validate(
            run.model_dump()
            | {
                "cpu_time_us": cpu,
                "wall_time_us": max(run.wall_time_us, cpu),
                "memory_bytes": memory,
                "stack_bytes": min(run.stack_bytes, memory),
            }
        )

    if cpu_us is not None or memory_bytes is not None:
        if version.run_limits is not None:
            version = replace(version, run_limits=limits(version.run_limits))
        else:
            version = replace(
                version,
                language_configurations=tuple(
                    config.model_copy(update={"run_limits": limits(config.run_limits)})
                    for config in version.language_configurations
                ),
            )
    try:
        admit_judging_version(policy, version)
    except ValueError:
        raise TestDataError(
            "Test data or judging limits exceed the configured node policy."
        ) from None
    return version


def author_cases(store, requested, retained):
    blobs, cases, names, points = {}, [], [], []
    seen = set()
    total = 0
    for item in requested:
        if isinstance(item, ExistingTestCase):
            if item.case_id in seen or item.case_id not in retained:
                raise TestDataError(
                    "An existing test case is duplicated or belongs to another version."
                )
            seen.add(item.case_id)
            old, filenames, weight = retained[item.case_id]
            cases.append(old.model_copy(update={"case_id": uuid4()}))
            names.append(filenames)
            points.append(weight)
            continue

        if isinstance(item, UploadedTestCase):
            data = uploaded_bytes(item)
            filenames = item.input_file.name, item.output_file.name
        else:
            data = item.input.encode(), item.output.encode()
            if max(map(len, data)) > 65536:
                raise TestDataError("A manual input or output exceeds 64 KiB.")
            filenames = None, None
        total += sum(map(len, data))
        if total > TEST_UPLOAD_BYTES:
            raise TestDataError("Total new test data exceeds 8 MiB.")
        refs = []
        for raw in data:
            ref = store.reference(raw)
            blobs[ref.digest] = (raw, ref)
            refs.append(ref)
        cases.append(v1.TestCase(case_id=uuid4(), input=refs[0], expected=refs[1]))
        names.append(filenames)
        points.append(1)
    return tuple(cases), tuple(names), points, blobs


async def direct_version(db, problem, request, artifacts, policy):
    if (
        not request.title.strip()
        or not request.statement.strip()
        or len(request.statement.encode()) > 262144
    ):
        raise ValueError("invalid public text")
    cases, names, _, blobs = author_cases(artifacts.store, request.test_cases or request.cases, {})
    version = JudgingVersion(
        uuid4(),
        problem.id,
        (),
        None,
        None,
        None,
        None,
        cases,
        io_mode=request.io_mode,
        input_file=request.input_file,
        output_file=request.output_file,
    )
    version = configure_judging(version, request, policy, artifacts.store, blobs)
    version = configure_languages(version, request.languages, policy)
    version = configure_run_limits(version, request, policy)
    for digest in sorted(blobs):
        await artifacts.put(db, *blobs[digest])
    return (
        ProblemVersion(
            id=version.version_id,
            problem_id=problem.id,
            title=request.title.strip(),
            statement=request.statement,
            source=request.source.strip() or None if request.source is not None else None,
            comparison="exact_bytes",
            public_samples=[sample.model_dump(mode="json") for sample in request.samples],
            **version.storage_configuration(),
        ),
        cases,
        names,
    )
