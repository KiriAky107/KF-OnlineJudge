"""Authorized immutable version projection; hidden references stay out of public DTOs."""

import re
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from kf_oj.contracts import judging as v1
from kf_oj.contracts import judging_v2 as v2
from kf_oj.contracts.judging_versions import Manifest
from kf_oj.contracts.problem_io import IOMode
from kf_oj.contracts.problems import (
    ProblemDetail,
    ProblemSummary,
    PublicLanguageConfiguration,
    PublicSample,
)


class ProblemUnavailable(ValueError):
    pass


async def statement_image(session, version_id: UUID, digest: str, *, contest=False) -> bytes:
    """Resolve only exact media references from an already authorized immutable version."""
    from sqlalchemy import select

    from kf_oj.modules.community.public import legacy_statement_image

    from .models import ProblemVersion, StatementImage
    from .repository import readable_version

    statement = await session.scalar(
        readable_version(version_id, contest=contest).with_only_columns(ProblemVersion.statement)
    )
    if not statement:
        raise ProblemUnavailable("problem version unavailable")

    for kind, value in re.findall(
        r"(?:\]\(|^ {0,3}\[[^\]\n]+\]:)[ \t]*<?/api/v1/"
        r"(admin/statement-images|discussions/images)/([a-f0-9]{64})(?=[\s)>]|$)",
        statement,
        re.MULTILINE,
    ):
        if digest != value:
            continue
        if kind == "discussions/images":
            data = await legacy_statement_image(session, digest)
        else:
            data = await session.scalar(
                select(StatementImage.data).where(StatementImage.digest == digest)
            )
        if data is not None:
            return data
    raise ProblemUnavailable("statement image unavailable")


def problem_summary(problem, version) -> ProblemSummary:
    return ProblemSummary(
        id=problem.id,
        slug=problem.slug,
        version_id=version.id,
        revision=version.revision,
        title=version.title,
        languages=tuple(version.languages),
    )


async def problem_detail(session, version_id: UUID, *, contest: bool = False) -> ProblemDetail:
    """Project a published version for the catalog or an already authorized contest."""
    from .difficulty import difficulty_levels
    from .learning_models import ProblemLearningMetadata
    from .repository import public_version

    row = await public_version(session, version_id, contest=contest)
    if row is None:
        raise ProblemUnavailable("problem version unavailable")
    version, problem = row
    metadata = await session.get(ProblemLearningMetadata, version.id)
    key = (metadata.difficulty_key or metadata.difficulty) if metadata else None
    levels = await difficulty_levels(session, {key}) if key else {}
    return project_problem_detail(problem, version, levels.get(key))


def project_problem_detail(problem, version, difficulty_level=None) -> ProblemDetail:
    return ProblemDetail(
        **problem_summary(problem, version).model_dump(),
        is_active_version=problem.active_version_id == version.id,
        statement=version.statement,
        source=version.source,
        io_mode=version.io_mode,
        judge_mode=version.judge_mode,
        code_templates=version.code_templates,
        input_file=version.input_file,
        output_file=version.output_file,
        samples=tuple(PublicSample.model_validate(s) for s in version.public_samples),
        difficulty_level=difficulty_level,
        run_limits=(
            v1.RunLimits.model_validate(version.run_limits)
            if version.judging_schema_version == 1
            else None
        ),
        language_configurations=tuple(
            PublicLanguageConfiguration.from_configuration(
                v2.LanguageConfiguration.model_validate(c)
            )
            for c in version.language_configurations or ()
        ),
    )


@dataclass(frozen=True)
class JudgingVersion:
    version_id: UUID
    problem_id: UUID
    languages: tuple[v1.Language | v2.Language, ...]
    toolchain: v1.Toolchain | None
    compile_limits: v1.RunLimits | None
    run_limits: v1.RunLimits | None
    job_wall_time_us: int | None
    cases: tuple[v1.TestCase, ...]
    judging_schema_version: int = 1
    language_configurations: tuple[v2.LanguageConfiguration, ...] = ()
    io_mode: IOMode = "stdio"
    input_file: str | None = None
    output_file: str | None = None
    judge_mode: v2.JudgeMode = v2.JudgeMode.STANDARD
    checker: v2.Checker | None = None
    weighted_cases: bool = False
    judge_case_mode: v2.JudgeCaseMode = v2.JudgeCaseMode.ALL
    user_extra_files: v2.ExtraFiles = field(default_factory=dict, repr=False)
    judge_extra_files: v2.ExtraFiles = field(default_factory=dict, repr=False)
    code_templates: v2.CodeTemplates = field(default_factory=dict, repr=False)

    def storage_configuration(self):
        return dict(
            languages=[v.value for v in self.languages],
            judging_schema_version=self.judging_schema_version,
            io_mode=self.io_mode,
            input_file=self.input_file,
            output_file=self.output_file,
            judge_mode=self.judge_mode.value,
            judge_case_mode=self.judge_case_mode.value,
            user_extra_files=self.user_extra_files,
            judge_extra_files=self.judge_extra_files,
            code_templates=self.code_templates,
            checker_language=self.checker.language if self.checker else None,
            checker_score_unit=self.checker.score_unit if self.checker else None,
            checker_artifact_digest=self.checker.source.digest if self.checker else None,
            checker_toolchain=self.checker.toolchain.model_dump(mode="json")
            if self.checker
            else None,
            checker_time_limit_ms=self.checker.run_limits.cpu_time_us // 1000
            if self.checker
            else 5000,
            checker_memory_limit_mb=self.checker.run_limits.memory_bytes // v1.MIB
            if self.checker
            else 256,
            language_configurations=[
                v.model_dump(mode="json") for v in self.language_configurations
            ]
            or None,
            toolchain=self.toolchain.model_dump(mode="json") if self.toolchain else None,
            compile_limits=self.compile_limits.model_dump(mode="json")
            if self.compile_limits
            else None,
            run_limits=self.run_limits.model_dump(mode="json") if self.run_limits else None,
            job_wall_time_us=self.job_wall_time_us,
        )

    def manifest(
        self,
        evaluation_id: UUID,
        submission_id: UUID,
        language: v1.Language | v2.Language,
        source: v1.ArtifactReference,
        *,
        cases: tuple[v1.TestCase, ...] | None = None,
        self_test: bool = False,
        contest_oi: bool | None = None,
    ) -> Manifest:
        """Build only from the immutable authorized version, preserving v1 wire bytes."""
        if language not in self.languages:
            raise ProblemUnavailable("language unavailable")
        fields = dict(
            schema_version=self.judging_schema_version,
            kind="judge.manifest",
            evaluation_id=evaluation_id,
            submission_id=submission_id,
            problem_version_id=self.version_id,
            language=language,
            source=source,
            cases=self.cases if cases is None else cases,
            self_test=self_test,
            comparison="exact_bytes",
        )
        if self.judging_schema_version == 1:
            if self.language_configurations or self.io_mode != "stdio":
                raise ProblemUnavailable("inconsistent legacy version")
            return v1.JobManifest(
                **fields,
                toolchain=self.toolchain,
                compile_limits=self.compile_limits,
                run_limits=self.run_limits,
                job_wall_time_us=self.job_wall_time_us,
            )
        if self.judging_schema_version != 2 or any(
            field is not None
            for field in (
                self.toolchain,
                self.compile_limits,
                self.run_limits,
                self.job_wall_time_us,
            )
        ):
            raise ProblemUnavailable("unsupported judging configuration")
        if tuple(c.language for c in self.language_configurations) != self.languages:
            raise ProblemUnavailable("inconsistent language configurations")
        configuration = next(c for c in self.language_configurations if c.language == language)
        standalone = self_test and self.judge_mode != v2.JudgeMode.INTERACTIVE
        mode = v2.JudgeMode.STANDARD if standalone else self.judge_mode
        checker = None if standalone else self.checker
        limits = configuration.model_dump(exclude={"language"})
        selected_cases = fields["cases"]
        if checker is not None:
            limits["job_wall_time_us"] = max(
                configuration.job_wall_time_us,
                configuration.compile_limits.wall_time_us
                + checker.compile_limits.wall_time_us
                + len(selected_cases)
                * (configuration.run_limits.wall_time_us + checker.run_limits.wall_time_us),
            )
        return v2.JobManifest(
            **fields,
            io_mode=self.io_mode,
            input_file=self.input_file,
            output_file=self.output_file,
            judge_mode=mode,
            checker=checker,
            judge_case_mode=v2.JudgeCaseMode.ALL if self_test else self.judge_case_mode,
            user_extra_files=self.user_extra_files,
            judge_extra_files={} if standalone else self.judge_extra_files,
            oi_scoring=checker is not None
            and (self.weighted_cases if contest_oi is None else contest_oi),
            **limits,
        )


async def contest_judging_manifests(session, version_ids):
    """Use the immutable version and artifact sizes, without opening any payload."""
    from .publication import admission_manifests
    from .repository import published_version
    from .service import ProblemService

    for version_id in version_ids:
        row = await published_version(session, version_id)
        projection = await ProblemService._judging_version(session, row)
        for manifest in admission_manifests(projection):
            yield manifest


async def contest_judging_requirements(session, version_ids):
    from sqlalchemy import select

    from .models import ProblemVersion

    return (
        await session.execute(
            select(
                ProblemVersion.languages,
                ProblemVersion.judging_schema_version,
                ProblemVersion.judge_mode,
                ProblemVersion.io_mode,
            ).where(ProblemVersion.id.in_(version_ids))
        )
    ).all()


async def rejudge_version_revision(session, version_id: UUID) -> int:
    from sqlalchemy import select

    from .models import ProblemVersion

    return (
        await session.scalars(
            select(ProblemVersion.revision).where(ProblemVersion.id == version_id)
        )
    ).one()


class ProblemPort(Protocol):
    async def for_self_test(
        self, session, version_id: UUID, *, accepted=False, account_id=None, contest=False
    ) -> JudgingVersion: ...

    async def for_submission(
        self, session, version_id: UUID, *, account_id=None, contest=False
    ) -> JudgingVersion: ...

    async def for_accepted_execution(self, session, version_id: UUID) -> JudgingVersion:
        """For a validated execution lease or a rejudge authorized inside the write transaction."""
        ...


@dataclass(frozen=True)
class LearningCandidate:
    problem_id: UUID
    version_id: UUID
    title: str
    tags: tuple[str, ...]
    difficulty: str | None
    metadata_revision: int
    available: bool
    slug: str
    is_current_version: bool
    prerequisite_tags: tuple[str, ...] = ()
    difficulty_score: int | None = None


async def learning_candidates(
    session,
    *,
    tags=(),
    difficulty=None,
    allowed_difficulties=(),
    match_any_tag=False,
    score_range: tuple[int | None, int | None] | None = None,
    limit=500,
) -> tuple[LearningCandidate, ...]:
    from .learning_metadata import candidates

    return await candidates(
        session,
        tags=tags,
        difficulty=difficulty,
        allowed_difficulties=allowed_difficulties,
        match_any_tag=match_any_tag,
        score_range=score_range,
        limit=limit,
    )


async def learning_versions(session, version_ids: set[UUID]) -> dict[UUID, LearningCandidate]:
    from .learning_metadata import versions

    return await versions(session, version_ids)


def learning_version_labels():
    """Project labels, effective difficulty and availability for published versions."""
    from sqlalchemy import func, select

    from .learning_models import ProblemLearningMetadata
    from .models import Problem, ProblemVersion

    return (
        select(
            ProblemVersion.id,
            ProblemVersion.title,
            ProblemLearningMetadata.difficulty,
            ProblemLearningMetadata.tags,
            ProblemLearningMetadata.revision.label("metadata_revision"),
            func.coalesce(
                ProblemLearningMetadata.difficulty_key, ProblemLearningMetadata.difficulty
            ).label("difficulty_key"),
            (Problem.enabled & (Problem.visibility == "public")).label("available"),
        )
        .join(Problem, Problem.id == ProblemVersion.problem_id)
        .outerjoin(
            ProblemLearningMetadata, ProblemLearningMetadata.problem_version_id == ProblemVersion.id
        )
        .where(ProblemVersion.published_at.is_not(None))
        .subquery()
    )


def oi_scoring_versions():
    """Project scoring weights for published OI versions, in case position order."""
    from sqlalchemy import select

    from .models import ProblemVersion

    return (
        select(ProblemVersion.id, ProblemVersion.oi_case_points.label("case_points"))
        .where(ProblemVersion.published_at.is_not(None), ProblemVersion.oi_case_points.is_not(None))
        .subquery()
    )


async def learning_selected(
    session, version_ids: set[UUID], *, current_only: bool = True
) -> dict[UUID, LearningCandidate]:
    from .learning_metadata import selected

    return await selected(session, version_ids, current_only=current_only)


@dataclass(frozen=True, slots=True)
class LearningDifficulty:
    label: str
    score: int


async def learning_difficulties(session, version_ids: set[UUID]) -> dict[UUID, LearningDifficulty]:
    from sqlalchemy import func, select

    from .learning_models import ProblemDifficultyLevel, ProblemLearningMetadata

    if not version_ids:
        return {}
    rows = await session.execute(
        select(
            ProblemLearningMetadata.problem_version_id,
            ProblemDifficultyLevel.label,
            ProblemDifficultyLevel.score,
        )
        .join(
            ProblemDifficultyLevel,
            ProblemDifficultyLevel.key
            == func.coalesce(
                ProblemLearningMetadata.difficulty_key, ProblemLearningMetadata.difficulty
            ),
        )
        .where(ProblemLearningMetadata.problem_version_id.in_(version_ids))
    )
    return {version_id: LearningDifficulty(label, score) for version_id, label, score in rows}


@dataclass(frozen=True)
class PublicDiagnosticSample:
    version_id: UUID
    ordinal: int
    input_bytes: bytes
    expected_bytes: bytes


async def diagnostic_version_available(session, version_id: UUID) -> bool:
    """Check that a currently enabled, published version can still run a diagnostic."""
    from .repository import public_version

    row = await public_version(session, version_id, admission=True)
    return row is not None and row[0].io_mode == "stdio"


async def public_diagnostic_sample(
    session, version_id: UUID, ordinal: int, *, contest: bool = False
) -> PublicDiagnosticSample:
    """Resolve an advertised sample by zero-based ordinal while holding the admission lock."""
    from base64 import b64decode
    from binascii import Error

    from .repository import public_version

    if ordinal < 0:
        raise ProblemUnavailable("public sample unavailable")
    row = await public_version(session, version_id, admission=True, contest=contest)
    if row is None or row[0].io_mode != "stdio" or ordinal >= len(row[0].public_samples):
        raise ProblemUnavailable("public sample unavailable")
    try:
        sample = PublicSample.model_validate(row[0].public_samples[ordinal])
        content = b64decode(sample.input, validate=True)
        expected = b64decode(sample.output, validate=True)
    except (Error, ValueError):
        raise ProblemUnavailable("public sample unavailable") from None
    if max(len(content), len(expected)) > 64 * 1024:
        raise ProblemUnavailable("public sample unavailable")
    return PublicDiagnosticSample(version_id, ordinal, content, expected)


def public_version_titles(*, version_id: UUID | None = None, lock: bool = False):
    """Select the version ID, title and problem code visible on the public problem page."""
    from sqlalchemy import select

    from .models import Problem, ProblemVersion

    query = (
        select(ProblemVersion.id, ProblemVersion.title, Problem.slug)
        .join(Problem, Problem.id == ProblemVersion.problem_id)
        .where(
            ProblemVersion.published_at.is_not(None),
            Problem.enabled.is_(True),
            Problem.visibility == "public",
        )
    )
    if version_id is not None:
        query = query.where(ProblemVersion.id == version_id)
    if lock:
        query = query.with_for_update(read=True, of=Problem)
    return query


def contest_only_version(version_id: UUID):
    from sqlalchemy import select

    from .models import Problem, ProblemVersion

    return (
        select(ProblemVersion.id)
        .join(Problem, Problem.id == ProblemVersion.problem_id)
        .where(ProblemVersion.id == version_id, Problem.visibility == "contest_only")
        .exists()
    )


def submission_version_labels(*, include_nonpublic: bool):
    """Select labels for submission history and indicate whether the public detail is readable."""
    from sqlalchemy import select

    from .models import Problem, ProblemVersion

    available = Problem.enabled & (Problem.visibility == "public")
    query = (
        select(ProblemVersion.id, Problem.slug, ProblemVersion.title, available.label("available"))
        .join(Problem, Problem.id == ProblemVersion.problem_id)
        .where(ProblemVersion.published_at.is_not(None))
    )
    if not include_nonpublic:
        query = query.where(available)
    return query.subquery()


async def editor_problem_titles(
    session, version_ids: tuple[UUID, ...], *, contest=False, account_id=None
) -> dict[UUID, str]:
    """Project only public, enabled versions, without judging data."""
    from sqlalchemy import select

    from .models import Problem, ProblemVersion
    from .repository import readable_visibility

    if not version_ids:
        return {}
    rows = await session.execute(
        select(ProblemVersion.id, ProblemVersion.title)
        .join(Problem, Problem.id == ProblemVersion.problem_id)
        .where(
            Problem.visibility != "hidden"
            if contest
            else readable_visibility(account_id, ProblemVersion.id),
            ProblemVersion.id.in_(version_ids),
            ProblemVersion.published_at.is_not(None),
            Problem.enabled.is_(True),
        )
    )
    return {version_id: title for version_id, title in rows}


async def learning_statement(session, version_id: UUID) -> tuple[str, str, int] | None:
    from .repository import public_version

    row = await public_version(session, version_id)
    if row is None:
        return None
    version, _ = row
    return version.title, version.statement, len(version.public_samples)


async def learning_review_problem(session, version_id: UUID) -> dict | None:
    """Project bounded public context for the restricted learning Worker."""
    from sqlalchemy import func, select

    return await session.scalar(select(func.kf_learning_review_problem(version_id)))


async def published_by(session, version_id: UUID, actor_id: UUID) -> bool:
    from sqlalchemy import select

    from .maintenance_models import ProblemMaintenanceOperation as Operation

    receipt = select(Operation.id).where(
        Operation.action == "publish",
        Operation.owner_id == actor_id,
        Operation.receipt["published_version_id"].astext == str(version_id),
    )
    return bool(await session.scalar(select(receipt.exists())))


def public_problem_count():
    from sqlalchemy import func

    from .repository import public_catalog

    return (
        public_catalog()
        .with_only_columns(func.count(), maintain_column_froms=True)
        .scalar_subquery()
    )


async def learning_problem_content(session, version_id: UUID, *, samples: bool) -> dict | None:
    """Read the published statement or samples using the learning Worker's public projection."""
    from sqlalchemy import func, select

    return await session.scalar(select(func.kf_learning_mcp_problem(version_id, samples)))


async def learning_problem_is_public(session, version_id: UUID) -> bool:
    return await learning_problem_identity(session, version_id) is not None


async def learning_problem_identity(session, version_id: UUID) -> tuple[str, str] | None:
    """Return the catalog slug and exact version title of a public problem."""
    from .models import Problem, ProblemVersion

    row = (
        await session.execute(
            _public_learning_version(version_id, Problem.slug, ProblemVersion.title)
        )
    ).one_or_none()
    return (row.slug, row.title) if row is not None else None


def learning_submission_title(version_id):
    """Public title for an owned submission, without reading unpublished problem content."""
    from .models import ProblemVersion

    return _public_learning_version(version_id, ProblemVersion.title).scalar_subquery()


def _public_learning_version(version_id, *columns):
    from sqlalchemy import select

    from .models import Problem, ProblemVersion

    return (
        select(*columns)
        .join(Problem, Problem.id == ProblemVersion.problem_id)
        .where(
            ProblemVersion.id == version_id,
            ProblemVersion.published_at.is_not(None),
            Problem.enabled,
            Problem.visibility == "public",
        )
    )
