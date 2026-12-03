"""Build an authored version from administrator test data and the configured node policy."""

from dataclasses import replace
from uuid import uuid4

from kf_oj.contracts import judging as v1
from kf_oj.contracts import judging_v2 as v2
from kf_oj.modules.problems.models import ProblemVersion
from kf_oj.modules.problems.public import JudgingVersion
from kf_oj.modules.problems.publication import admit_judging_version


def configure_languages(version, languages, policy):
    if len(set(languages)) != len(languages):
        raise ValueError("duplicate language")
    legacy = policy.legacy if isinstance(policy, v2.AdmissionRegistry) else policy
    multi = policy.multi_runtime if isinstance(policy, v2.AdmissionRegistry) else policy
    if (version.toolchain or not isinstance(multi, v2.AdmissionPolicy)) and all(
        lang.value in ("c17", "cpp20") for lang in languages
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


async def direct_version(db, problem, request, artifacts, policy):
    if (
        not request.title.strip()
        or not request.statement.strip()
        or len(request.statement.encode()) > 262144
    ):
        raise ValueError("invalid public text")
    blobs = {}
    cases = []
    for test in request.cases:
        refs = []
        for value in (test.input, test.output):
            data = value.encode()
            ref = artifacts.store.reference(data)
            blobs[ref.digest] = (data, ref)
            refs.append(ref)
        cases.append(v1.TestCase(case_id=uuid4(), input=refs[0], expected=refs[1]))
    version = JudgingVersion(uuid4(), problem.id, (), None, None, None, None, tuple(cases))
    version = configure_languages(version, request.languages, policy)
    admit_judging_version(policy, version)
    for digest in sorted(blobs):
        await artifacts.put(db, *blobs[digest])
    return ProblemVersion(
        id=version.version_id,
        problem_id=problem.id,
        title=request.title.strip(),
        statement=request.statement,
        comparison="exact_bytes",
        public_samples=[],
        **version.storage_configuration(),
    ), cases
