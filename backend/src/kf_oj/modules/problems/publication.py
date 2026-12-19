"""One admission and immutable publication path for local and web imports."""

from uuid import uuid4

from sqlalchemy import func, select

from kf_oj.contracts import judging_v2 as v2
from kf_oj.contracts.judging import MAX_SOURCE_BYTES, ArtifactReference
from kf_oj.modules.problems import repository
from kf_oj.modules.problems.import_format import ProblemImport
from kf_oj.modules.problems.models import ProblemCase, ProblemVersion
from kf_oj.modules.problems.public import JudgingVersion, ProblemUnavailable


def admit_version(policy, manifest, version_id, problem_id, cases):
    legacy = isinstance(manifest, ProblemImport)
    projection = JudgingVersion(
        version_id,
        problem_id,
        manifest.languages,
        manifest.toolchain if legacy else None,
        manifest.compile_limits if legacy else None,
        manifest.run_limits if legacy else None,
        manifest.job_wall_time_us if legacy else None,
        cases,
        manifest.schema_version,
        () if legacy else manifest.language_configurations,
    )
    admit_judging_version(policy, projection)
    return projection


def admission_manifests(projection):
    for language in projection.languages:
        yield projection.manifest(
            uuid4(),
            uuid4(),
            language,
            ArtifactReference(digest="0" * 64, bytes=MAX_SOURCE_BYTES),
        )


def admit_judging_version(policy, projection):
    for manifest in admission_manifests(projection):
        v2.admit_manifest(policy, manifest, 1)


async def publish_version(session, problem, manifest, preview, version_id, cases):
    """Caller holds the logical slug/row locks and has made all artifacts durable."""
    legacy = isinstance(manifest, ProblemImport)
    version = ProblemVersion(
        id=version_id,
        problem_id=problem.id,
        title=manifest.title,
        statement=preview.statement,
        languages=[lang.value for lang in manifest.languages],
        judging_schema_version=manifest.schema_version,
        language_configurations=None
        if legacy
        else [c.model_dump(mode="json") for c in manifest.language_configurations],
        toolchain=manifest.toolchain.model_dump(mode="json") if legacy else None,
        compile_limits=manifest.compile_limits.model_dump(mode="json") if legacy else None,
        run_limits=manifest.run_limits.model_dump(mode="json") if legacy else None,
        job_wall_time_us=manifest.job_wall_time_us if legacy else None,
        comparison=manifest.comparison,
        oi_case_points=None if manifest.oi_case_points is None else list(manifest.oi_case_points),
        public_samples=[s.model_dump(mode="json") for s in preview.samples],
    )
    names = tuple((case.input_file, case.expected_file) for case in manifest.cases)
    return await persist_published_version(session, problem, version, cases, names)


async def persist_published_version(session, problem, version, cases, names):
    if not problem.enabled:
        raise ProblemUnavailable("problem disabled")
    version.revision = await repository.next_revision(session, problem.id)
    session.add(version)
    await session.flush()
    for position, (case, (input_name, output_name)) in enumerate(zip(cases, names, strict=True)):
        session.add(
            ProblemCase(
                id=case.case_id,
                version_id=version.id,
                position=position,
                input_digest=case.input.digest,
                expected_digest=case.expected.digest,
                input_name=input_name,
                output_name=output_name,
            )
        )
    await session.flush()
    version.published_at = await session.scalar(select(func.now()))
    problem.active_version_id = version.id
    await session.flush()
    return version
