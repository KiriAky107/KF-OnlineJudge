import base64
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4, uuid5

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from kf_oj.contracts import judging_v2 as v2
from kf_oj.contracts.judging import (
    MAX_PACKAGE_BYTES,
    MAX_SOURCE_BYTES,
    ArtifactReference,
    Language,
    RunLimits,
    TestCase,
    Toolchain,
    Verdict,
    decode_wire,
)
from kf_oj.contracts.problems import (
    CatalogOverview,
    CatalogProblem,
    ProblemDetail,
    ProblemPage,
    PublicSample,
    SolveStatus,
)
from kf_oj.infra.artifacts.models import Artifact
from kf_oj.infra.artifacts.repository import ArtifactRepository
from kf_oj.infra.cache_revisions import PublicProjection
from kf_oj.infra.redis import RedisServices
from kf_oj.modules.contests.public import next_oi_end
from kf_oj.modules.identity.public import Principal
from kf_oj.modules.problems import repository
from kf_oj.modules.problems.difficulty import difficulty_levels
from kf_oj.modules.problems.import_format import ImportEnvelope, ProblemImport
from kf_oj.modules.problems.learning_models import ProblemLearningMetadata
from kf_oj.modules.problems.local_files import LocalImportFiles
from kf_oj.modules.problems.models import Problem, ProblemVersion
from kf_oj.modules.problems.public import (
    JudgingVersion,
    ProblemUnavailable,
    problem_detail,
    problem_summary,
    statement_image,
)
from kf_oj.modules.problems.publication import admit_version, publish_version
from kf_oj.modules.submissions.public import (
    catalog_progress,
    catalog_statistics,
    version_acceptance_rates,
)


class ProblemService:
    def __init__(
        self,
        sessions: async_sessionmaker,
        artifacts: ArtifactRepository | None = None,
        policy: v2.NodeAdmission | None = None,
        *,
        redis: RedisServices | None = None,
    ):
        self.redis = redis
        self.sessions, self.artifacts, self.policy = sessions, artifacts, policy

    async def import_directory(self, root: Path, manifest_file: str = "problem.json") -> UUID:
        if self.artifacts is None or self.policy is None:
            raise ValueError("artifact store and trusted node policy required for import")
        files = LocalImportFiles(root)
        try:
            manifest = decode_wire(ImportEnvelope, files.read(manifest_file, 256 * 1024)).root
            stdout_limit = (
                manifest.run_limits.stdout_bytes
                if isinstance(manifest, ProblemImport)
                else min(c.run_limits.stdout_bytes for c in manifest.language_configurations)
            )
            statement = files.read(manifest.statement_file, 256 * 1024).decode("utf-8")
            if not statement or "\x00" in statement or "\x00" in manifest.title:
                raise ValueError("invalid public text")
            # Read the complete bounded package before writing anything. Public samples are
            # separately declared, at most 64 KiB each, and never inferred from hidden tests.
            remaining = MAX_PACKAGE_BYTES - MAX_SOURCE_BYTES
            payloads = []
            for case in manifest.cases:
                data = files.read(case.input_file, remaining)
                remaining -= len(data)
                answer = files.read(case.expected_file, min(remaining, stdout_limit))
                remaining -= len(answer)
                payloads.append((data, answer))
            samples = tuple(
                PublicSample(
                    input=base64.b64encode(files.read(s.input_file, 65536)).decode("ascii"),
                    output=base64.b64encode(files.read(s.output_file, 65536)).decode("ascii"),
                )
                for s in manifest.samples
            )
        finally:
            files.close()
        version_id = uuid4()
        cases = tuple(
            TestCase(
                case_id=uuid5(version_id, case.key),
                input=self.artifacts.store.reference(data),
                expected=self.artifacts.store.reference(answer),
            )
            for case, (data, answer) in zip(manifest.cases, payloads, strict=True)
        )
        admit_version(self.policy, manifest, version_id, uuid4(), cases)
        async with self.sessions.begin() as session:
            # Lock existing and not-yet-existing logical slugs before assigning revisions.
            await repository.lock_slug(session, manifest.slug)
            problem = await repository.lock_problem(session, manifest.slug)
            if problem is None:
                problem = Problem(id=uuid4(), slug=manifest.slug)
                session.add(problem)
                await session.flush()
            if not problem.enabled:
                raise ProblemUnavailable("problem disabled")
            # Consistent digest lock order avoids deadlocks between overlapping imports/jobs.
            unique = {
                ref.digest: (data, ref)
                for case, (input_bytes, answer_bytes) in zip(cases, payloads, strict=True)
                for data, ref in [(input_bytes, case.input), (answer_bytes, case.expected)]
            }
            for digest in sorted(unique):
                data, reference = unique[digest]
                await self.artifacts.put(session, data, reference)
            await publish_version(
                session,
                problem,
                manifest,
                SimpleNamespace(statement=statement, samples=samples),
                version_id,
                cases,
            )
        return version_id

    async def list(
        self,
        *,
        after: str | None = None,
        limit: int = 20,
        search: str | None = None,
        difficulty: str | None = None,
        difficulty_key: str | None = None,
        tag: str | None = None,
        principal: Principal | None = None,
        solve_status: SolveStatus | None = None,
    ) -> ProblemPage:
        if not 1 <= limit <= 100:
            raise ValueError("invalid page limit")

        async def load(session):
            query = repository.catalog_query(
                after,
                limit + 1,
                search=search,
                difficulty=difficulty,
                difficulty_key=difficulty_key,
                tag=tag,
                progress=catalog_progress(principal) if principal else None,
                solve_status=solve_status,
            )
            rows = (await session.execute(query)).all()
            visible = rows[:limit]
            items = await self._catalog_items(session, visible)
            return ProblemPage(
                items=items,
                next_after=visible[-1][0].slug if len(rows) > limit else None,
            )

        if principal is not None or self.redis is None or not self.redis.configured:
            async with self.sessions() as session:
                return await load(session)

        async def load_projection(session):
            now = datetime.now(UTC)
            page = await load(session)
            return PublicProjection(page, await next_oi_end(session, now))

        return await self.redis.public_value(
            self.sessions,
            "problems",
            ProblemPage,
            load_projection,
            ttl=20,
            variant=json.dumps((after, limit, search, difficulty, difficulty_key, tag)),
        )

    async def random_version(self) -> UUID | None:
        async with self.sessions() as session:
            return await session.scalar(
                repository.public_catalog()
                .with_only_columns(ProblemVersion.id)
                .order_by(func.random())
                .limit(1)
            )

    async def overview(self) -> CatalogOverview:
        async with self.sessions() as session:
            catalog = repository.public_catalog()
            rows = (
                await session.execute(
                    catalog.order_by(ProblemVersion.published_at.desc(), Problem.slug).limit(6)
                )
            ).all()
            count = await session.scalar(
                catalog.with_only_columns(func.count(), maintain_column_froms=True)
            )
            tags = catalog.with_only_columns(
                Problem.id,
                func.jsonb_array_elements_text(ProblemLearningMetadata.tags).label("tag"),
            ).subquery()
            tag_counts = await session.execute(
                select(tags.c.tag, func.count(tags.c.id.distinct()))
                .group_by(tags.c.tag)
                .order_by(tags.c.tag)
            )
            return CatalogOverview(
                problem_count=count,
                tag_counts=dict(tag_counts.all()),
                latest=await self._catalog_items(session, rows),
            )

    async def _catalog_items(self, session, visible):
        counts = await catalog_statistics(session, tuple(row[0].id for row in visible))
        levels = await difficulty_levels(
            session,
            {
                metadata.difficulty_key or metadata.difficulty
                for _, _, metadata, *_ in visible
                if metadata is not None and metadata.difficulty is not None
            },
        )
        items = []
        for problem, version, metadata, *progress in visible:
            stats = counts.get(problem.id)
            verdicts = stats.verdict_counts if stats else {}
            items.append(
                CatalogProblem(
                    **problem_summary(problem, version).model_dump(),
                    solve_status=progress[0] if progress else None,
                    difficulty=metadata.difficulty if metadata else None,
                    difficulty_level=levels.get(metadata.difficulty_key or metadata.difficulty)
                    if metadata
                    else None,
                    tags=tuple(metadata.tags) if metadata else (),
                    accepted_submissions=verdicts.get(Verdict.ACCEPTED, 0),
                    judged_submissions=sum(verdicts.values()),
                    total_submissions=stats.total if stats else 0,
                    verdict_counts=verdicts,
                )
            )
        return tuple(items)

    async def levels(self):
        async with self.sessions() as session:
            return tuple((await difficulty_levels(session)).values())

    async def image(self, version_id: UUID, digest: str) -> bytes:
        async with self.sessions() as session:
            return await statement_image(session, version_id, digest)

    async def acceptance_rates(self, versions: "list[UUID]") -> dict[UUID, float]:
        visible = (
            select(ProblemVersion.id)
            .join(Problem, Problem.id == ProblemVersion.problem_id)
            .where(
                ProblemVersion.id.in_(versions),
                ProblemVersion.published_at.is_not(None),
                Problem.enabled.is_(True),
                Problem.visibility == "public",
            )
        )
        async with self.sessions() as session:
            return await version_acceptance_rates(session, visible)

    async def detail(self, version_id: UUID) -> ProblemDetail:
        if self.redis is None:
            async with self.sessions() as session:
                return await problem_detail(session, version_id)
        return await self.redis.public_value(
            self.sessions,
            "problem-details",
            ProblemDetail,
            lambda session: problem_detail(session, version_id),
            ttl=90,
            variant=str(version_id),
        )

    async def detail_by_slug(self, slug: str) -> ProblemDetail:
        normalized = slug.strip().lower()
        if not normalized:
            raise ProblemUnavailable("problem unavailable")

        async def _load(session):
            version_id = await repository.public_version_id_by_slug(session, normalized)
            if version_id is None:
                raise ProblemUnavailable("problem unavailable")
            return await problem_detail(session, version_id)

        if self.redis is None:
            async with self.sessions() as session:
                return await _load(session)
        return await self.redis.public_value(
            self.sessions,
            "problem-details",
            ProblemDetail,
            _load,
            ttl=90,
            variant=f"slug:{normalized}",
        )

    async def for_submission(
        self, session, version_id: UUID, *, account_id=None, contest=False
    ) -> JudgingVersion:
        if self.artifacts is None:
            raise ProblemUnavailable("artifact service unavailable")
        row = await repository.public_version(
            session, version_id, admission=True, account_id=account_id, contest=contest
        )
        return await self._judging_version(session, row)

    async def for_accepted_execution(self, session, version_id: UUID) -> JudgingVersion:
        # WorkerAccess validates the lease and binding. Rejudge verifies administrator
        # authority and uses the original submission's immutable version.
        row = await repository.published_version(session, version_id)
        return await self._judging_version(session, row)

    async def for_self_test(
        self, session, version_id: UUID, *, accepted=False, account_id=None, contest=False
    ):
        row = (
            await repository.published_version(session, version_id)
            if accepted
            else await repository.public_version(
                session, version_id, admission=True, account_id=account_id, contest=contest
            )
        )
        return await self._judging_version(session, row, include_cases=False)

    @staticmethod
    async def _judging_version(session, row, *, include_cases=True):
        if row is None:
            raise ProblemUnavailable("problem version unavailable")
        version, problem = row
        cases = await repository.ordered_cases(session, version.id) if include_cases else ()
        refs = []
        digests = {d for case in cases for d in (case.input_digest, case.expected_digest)}
        checker_digest = (
            version.checker_artifact_digest
            if include_cases or version.judge_mode == v2.JudgeMode.INTERACTIVE
            else None
        )
        if checker_digest is not None:
            digests.add(checker_digest)
        records = {
            a.digest: a
            for a in await session.scalars(select(Artifact).where(Artifact.digest.in_(digests)))
        }
        for case in cases:
            input_record = records.get(case.input_digest)
            answer_record = records.get(case.expected_digest)
            if (
                not input_record
                or not answer_record
                or input_record.state != "ready"
                or answer_record.state != "ready"
            ):
                raise ProblemUnavailable("problem artifacts unavailable")
            refs.append(
                TestCase(
                    case_id=case.id,
                    input=ArtifactReference(digest=case.input_digest, bytes=input_record.bytes),
                    expected=ArtifactReference(
                        digest=case.expected_digest, bytes=answer_record.bytes
                    ),
                )
            )
        checker = None
        if checker_digest is not None:
            artifact = records.get(checker_digest)
            if artifact is None or artifact.state != "ready":
                raise ProblemUnavailable("checker artifact unavailable")
            checker = v2.checker_configuration(
                ArtifactReference(digest=artifact.digest, bytes=artifact.bytes),
                v2.RuntimeIdentity.model_validate(version.checker_toolchain),
                version.checker_time_limit_ms,
                version.checker_memory_limit_mb,
                version.checker_score_unit,
            )
        return JudgingVersion(
            version.id,
            problem.id,
            tuple(
                (Language if version.judging_schema_version == 1 else v2.Language)(v)
                for v in version.languages
            ),
            Toolchain.model_validate(version.toolchain)
            if version.judging_schema_version == 1
            else None,
            RunLimits.model_validate(version.compile_limits)
            if version.judging_schema_version == 1
            else None,
            RunLimits.model_validate(version.run_limits)
            if version.judging_schema_version == 1
            else None,
            version.job_wall_time_us,
            tuple(refs),
            version.judging_schema_version,
            tuple(
                v2.LanguageConfiguration.model_validate(c)
                for c in version.language_configurations or ()
            ),
            io_mode=version.io_mode,
            input_file=version.input_file,
            output_file=version.output_file,
            judge_mode=v2.JudgeMode(version.judge_mode),
            checker=checker,
            judge_case_mode=v2.JudgeCaseMode(version.judge_case_mode),
            user_extra_files=version.user_extra_files,
            judge_extra_files=version.judge_extra_files,
            code_templates=version.code_templates,
            weighted_cases=version.oi_case_points is not None,
        )
