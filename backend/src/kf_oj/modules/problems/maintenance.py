"""Administrator transactions; no evaluation writes or private data in projections."""

import asyncio
import hashlib
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from uuid import uuid4, uuid5

from sqlalchemy import func, or_, select, text
from sqlalchemy.dialects.postgresql import insert

from kf_oj.contracts import judging_v2 as v2
from kf_oj.contracts.admin_problems import CandidatePreview
from kf_oj.contracts.judging import ArtifactReference, TestCase
from kf_oj.contracts.problem_learning import LearningMetadataView
from kf_oj.contracts.problem_maintenance import (
    TEST_PREVIEW_BYTES,
    ExistingTestCase,
    MaintainedProblem,
    MaintainedProblemPage,
    MaintainedVersion,
    MaintainedVersionPage,
    MaintenanceReceipt,
    ProblemEditor,
    ReviseProblem,
    TestCaseInfo,
    TestCasePreview,
)
from kf_oj.infra.raster import normalize_raster
from kf_oj.modules.identity.public import MaintenanceDenied, ProblemMaintenancePort
from kf_oj.modules.operations.public import MaintenanceAuditPort
from kf_oj.modules.problems import repository
from kf_oj.modules.problems.authoring import (
    author_cases,
    checker_capability,
    checker_policy,
    configure_judging,
    configure_languages,
    configure_run_limits,
    direct_version,
)
from kf_oj.modules.problems.candidate_validation import validate_candidate
from kf_oj.modules.problems.difficulty import save_difficulty, select_difficulty_key
from kf_oj.modules.problems.import_format import ImportEnvelope
from kf_oj.modules.problems.import_models import (
    CandidateCase,
    ProblemCandidate,
    ProblemImportOperation,
)
from kf_oj.modules.problems.imports import ImportConflict, ImportMissing, ImportUnavailable
from kf_oj.modules.problems.learning_models import ProblemLearningMetadata
from kf_oj.modules.problems.maintenance_models import ProblemMaintenanceOperation
from kf_oj.modules.problems.models import Problem, ProblemCase, ProblemVersion, StatementImage
from kf_oj.modules.problems.public import problem_summary, project_problem_detail
from kf_oj.modules.problems.publication import (
    admit_version,
    persist_published_version,
    publish_version,
)
from kf_oj.modules.problems.service import ProblemService
from kf_oj.modules.problems.test_files import encode, prepare_test_cases
from kf_oj.modules.submissions.public import queue_problem_version_rejudge


def project_problem(problem, version):
    return MaintainedProblem(
        id=problem.id,
        slug=problem.slug,
        enabled=problem.enabled,
        visibility=problem.visibility,
        active_version_id=problem.active_version_id,
        revision=version.revision if version else 0,
        title=version.title if version else None,
        created_at=problem.created_at,
    )


def project_learning_metadata(version_id, row):
    return LearningMetadataView(
        problem_version_id=version_id,
        tags=tuple(row.tags) if row else (),
        prerequisite_tags=tuple(row.prerequisite_tags) if row else (),
        difficulty=row.difficulty if row else None,
        difficulty_key=row.difficulty_key if row else None,
        revision=row.revision if row else 0,
    )


async def save_version_metadata(session, version_id, body, inherited=None):
    key = await select_difficulty_key(session, body, inherited)
    prerequisites = body.prerequisite_tags
    if prerequisites is None:
        prerequisites = inherited.prerequisite_tags if inherited else ()
    if body.tags or prerequisites or body.difficulty is not None:
        session.add(
            ProblemLearningMetadata(
                problem_version_id=version_id,
                tags=list(body.tags),
                prerequisite_tags=list(prerequisites),
                difficulty=body.difficulty,
                difficulty_key=key,
                revision=1,
            )
        )


class ProblemMaintenance:
    def __init__(
        self,
        sessions,
        identity: ProblemMaintenancePort,
        audit: MaintenanceAuditPort,
        artifacts=None,
        policy=None,
    ):
        self.sessions, self.identity, self.audit = sessions, identity, audit
        self.artifacts, self.policy = artifacts, policy
        self._publishing = asyncio.Semaphore(2)
        self._image_slots = asyncio.Semaphore(2)

    async def upload_statement_image(self, principal, content: bytes, media_type: str):
        # Cancellation of the HTTP request does not stop the decoder thread.
        await self._image_slots.acquire()
        conversion = asyncio.create_task(
            asyncio.to_thread(
                normalize_raster, content, media_type, (1920, 1920), allow_animated=True
            )
        )
        conversion.add_done_callback(lambda _: self._image_slots.release())
        data = await asyncio.shield(conversion)
        digest = hashlib.sha256(data).hexdigest()
        async with self.transaction(principal) as session:
            await session.execute(
                insert(StatementImage)
                .values(digest=digest, author_id=principal.account_id, data=data)
                .on_conflict_do_nothing()
            )
        return digest

    async def preview_statement_image(self, principal, digest):
        async with self.transaction(principal) as session:
            return await session.scalar(
                select(StatementImage.data).where(StatementImage.digest == digest)
            )

    def spj_policy(self):
        return checker_policy(checker_capability(self.policy, v2.JudgeMode.SPJ))

    @asynccontextmanager
    async def transaction(self, principal):
        async with self.sessions.begin() as session:
            await session.execute(text("SET LOCAL statement_timeout='5s'"))
            await session.execute(text("SET LOCAL lock_timeout='2s'"))
            await self.identity.require_problem_maintenance(session, principal)
            yield session

    async def page(
        self,
        principal,
        *,
        after=None,
        limit=20,
        enabled=None,
        visibility=None,
        difficulty=None,
        judge_mode=None,
        search=None,
    ):
        if not 1 <= limit <= 100:
            raise ValueError("invalid page limit")
        async with self.transaction(principal) as session:
            q = select(Problem, ProblemVersion).outerjoin(
                ProblemVersion, Problem.active_version_id == ProblemVersion.id
            )
            if judge_mode:
                q = q.where(ProblemVersion.judge_mode == judge_mode)
            if search:
                q = q.where(
                    or_(
                        Problem.slug.icontains(search, autoescape=True),
                        ProblemVersion.title.icontains(search, autoescape=True),
                    )
                )
            if visibility:
                q = q.where(Problem.visibility == visibility)
            if difficulty:
                q = q.join(
                    ProblemLearningMetadata,
                    ProblemLearningMetadata.problem_version_id == ProblemVersion.id,
                ).where(
                    func.coalesce(
                        ProblemLearningMetadata.difficulty_key, ProblemLearningMetadata.difficulty
                    )
                    == difficulty
                )
            if after is not None:
                q = q.where(Problem.slug > after)
            if enabled is not None:
                q = q.where(Problem.enabled == enabled)
            rows = list(await session.execute(q.order_by(Problem.slug).limit(limit + 1)))
            return MaintainedProblemPage(
                items=tuple(project_problem(*r) for r in rows[:limit]),
                next_after=rows[limit - 1][0].slug if len(rows) > limit else None,
            )

    async def set_visibility(self, principal, problem_id, visibility):
        async with self.transaction(principal) as db:
            problem = await db.get(Problem, problem_id, with_for_update=True)
            if problem is None:
                raise ImportMissing("problem unavailable")
            problem.visibility = visibility
            version = await db.get(ProblemVersion, problem.active_version_id)
            return project_problem(problem, version)

    async def by_slug(self, principal, slug):
        async with self.transaction(principal) as session:
            row = (
                await session.execute(
                    select(Problem, ProblemVersion)
                    .outerjoin(ProblemVersion, Problem.active_version_id == ProblemVersion.id)
                    .where(Problem.slug == slug)
                )
            ).one_or_none()
            if row is None:
                raise ImportMissing("problem unavailable")
            return project_problem(*row)

    async def detail(self, principal, problem_id):
        async with self.transaction(principal) as session:
            problem = await session.get(Problem, problem_id)
            if problem is None:
                raise ImportMissing("problem unavailable")
            version = (
                await session.get(ProblemVersion, problem.active_version_id)
                if problem.active_version_id
                else None
            )
            return project_problem(problem, version)

    async def versions(self, principal, problem_id, *, before=None, limit=20):
        if not 1 <= limit <= 100 or (before is not None and before < 1):
            raise ValueError("invalid page limit")
        async with self.transaction(principal) as session:
            problem = await session.get(Problem, problem_id)
            if problem is None:
                raise ImportMissing("problem unavailable")
            count = (
                select(func.count())
                .where(ProblemCase.version_id == ProblemVersion.id)
                .scalar_subquery()
            )
            q = select(ProblemVersion, count).where(
                ProblemVersion.problem_id == problem_id, ProblemVersion.published_at.is_not(None)
            )
            if before is not None:
                q = q.where(ProblemVersion.revision < before)
            rows = list(
                await session.execute(q.order_by(ProblemVersion.revision.desc()).limit(limit + 1))
            )
            return MaintainedVersionPage(
                items=tuple(
                    MaintainedVersion(
                        **problem_summary(problem, v).model_dump(),
                        published_at=v.published_at,
                        case_count=n,
                    )
                    for v, n in rows[:limit]
                ),
                next_before=rows[limit - 1][0].revision if len(rows) > limit else None,
            )

    async def editor(self, principal, problem_id):
        async with self.transaction(principal) as session:
            problem = await session.get(Problem, problem_id)
            if problem is None or problem.active_version_id is None:
                raise ImportMissing("problem unavailable")
            version = await session.get(ProblemVersion, problem.active_version_id)
            if version is None or version.published_at is None:
                raise ImportMissing("published version unavailable")
            metadata = await session.get(ProblemLearningMetadata, version.id)
            cases = await repository.ordered_cases(session, version.id)
            judging = await ProblemService._judging_version(session, (version, problem))
            checker = {}
            if judging.checker is not None:
                source = await self.artifacts.read(session, judging.checker.source)
                checker = dict(
                    checker_source=source.decode("utf-8"),
                    checker_language=version.checker_language,
                    checker_score_unit=version.checker_score_unit,
                    checker_time_limit_ms=version.checker_time_limit_ms,
                    checker_memory_limit_mb=version.checker_memory_limit_mb,
                )
            entries = tuple(
                TestCaseInfo(
                    case_id=row.id,
                    input_name=row.input_name or f"{row.position + 1}.in",
                    output_name=row.output_name or f"{row.position + 1}.out",
                    input_bytes=case.input.bytes,
                    output_bytes=case.expected.bytes,
                )
                for row, case in zip(cases, judging.cases, strict=True)
            )
            return ProblemEditor(
                enabled=problem.enabled,
                detail=project_problem_detail(problem, version),
                metadata=project_learning_metadata(version.id, metadata),
                case_count=len(entries),
                test_cases=entries,
                judge_case_mode=version.judge_case_mode,
                user_extra_files=version.user_extra_files,
                judge_extra_files=version.judge_extra_files,
                **checker,
            )

    async def prepare_test_cases(self, principal, body):
        if self._publishing.locked():
            raise ImportUnavailable("publication unavailable")
        async with self._publishing:
            async with self.transaction(principal):
                pass
            task = asyncio.create_task(asyncio.to_thread(prepare_test_cases, body))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise

    async def test_case_preview(self, principal, version_id, case_id):
        if self.artifacts is None or self._publishing.locked():
            raise ImportUnavailable("test preview unavailable")
        async with self._publishing, self.transaction(principal) as session:
            row = await repository.published_version(session, version_id)
            if row is None:
                raise ImportMissing("published version unavailable")
            projection = await ProblemService._judging_version(session, row)
            case = next((case for case in projection.cases if case.case_id == case_id), None)
            if case is None:
                raise ImportMissing("test case unavailable")
            store = self.artifacts.store
            return TestCasePreview(
                input_prefix=encode(
                    await asyncio.to_thread(store.verified_prefix, case.input, TEST_PREVIEW_BYTES)
                ),
                output_prefix=encode(
                    await asyncio.to_thread(
                        store.verified_prefix, case.expected, TEST_PREVIEW_BYTES
                    )
                ),
            )

    async def receipt(self, principal, operation_id):
        async with self.transaction(principal) as session:
            row = await session.get(ProblemMaintenanceOperation, operation_id)
            if row is None or row.owner_id != principal.account_id:
                raise ImportMissing("operation unavailable")
            return MaintenanceReceipt.model_validate(row.receipt)

    async def _replay(self, session, principal, action, body, target):
        request = body.model_dump(mode="json")
        if isinstance(body, ReviseProblem) and "io_mode" in body.model_fields_set:
            request["io_mode"] = body.io_mode
        digest = hashlib.sha256(
            json.dumps(
                {
                    "action": action,
                    "target": str(target),
                    "request": request,
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        key = int.from_bytes(hashlib.sha256(body.operation_id.bytes).digest()[:4], signed=True)
        await session.execute(text("SELECT pg_advisory_xact_lock(1262907470,:key)"), {"key": key})
        row = await session.get(ProblemMaintenanceOperation, body.operation_id)
        if row is not None:
            if row.owner_id != principal.account_id:
                raise ImportMissing("operation unavailable")
            if row.action != action or row.request_digest != digest:
                raise ImportConflict("operation UUID already bound")
            return digest, MaintenanceReceipt.model_validate(row.receipt)
        return digest, None

    async def _record(
        self,
        session,
        principal,
        request,
        action,
        digest,
        problem,
        version,
        published=None,
        *,
        rejudge_job_id=None,
    ):
        receipt = MaintenanceReceipt(
            operation_id=request.operation_id,
            action=action,
            completed_at=await session.scalar(select(func.clock_timestamp())),
            problem=project_problem(problem, version),
            published_version_id=published,
            rejudge_job_id=rejudge_job_id,
        )
        session.add(
            ProblemMaintenanceOperation(
                id=request.operation_id,
                owner_id=principal.account_id,
                authorization_version=principal.authorization_version,
                action=action,
                request_digest=digest,
                receipt=receipt.model_dump(mode="json"),
            )
        )
        await self.audit.record(
            session,
            principal.account_id,
            principal.authorization_version,
            request.operation_id,
            {"publish": "published", "disable": "disabled", "restore": "restored"}[action],
            published if action == "publish" else problem.id,
        )
        await session.flush()
        return receipt

    async def publish(self, principal, request):
        if self.artifacts is None or self.policy is None or self._publishing.locked():
            raise ImportUnavailable("publication unavailable")
        async with self._publishing:
            async with self.transaction(principal) as session:
                digest, replay = await self._replay(
                    session, principal, "publish", request, request.import_operation_id
                )
                if replay:
                    return replay
                op = await session.get(
                    ProblemImportOperation, request.import_operation_id, with_for_update=True
                )
                if op is None or op.owner_id != principal.account_id:
                    raise ImportMissing("candidate unavailable")
                if (
                    op.state != "ready"
                    or op.candidate_id != request.candidate_id
                    or op.authorization_version != principal.authorization_version
                    or op.expires_at <= await session.scalar(select(func.clock_timestamp()))
                ):
                    raise ImportConflict("candidate no longer publishable")
                candidate = await session.get(ProblemCandidate, op.candidate_id)
                if candidate is None or candidate.operation_id != op.id:
                    raise ImportUnavailable("candidate unavailable")
                manifest = ImportEnvelope.model_validate(candidate.manifest).root
                preview = CandidatePreview.model_validate(candidate.preview)
                rows = list(
                    await session.scalars(
                        select(CandidateCase)
                        .where(CandidateCase.candidate_id == candidate.id)
                        .order_by(CandidateCase.position)
                    )
                )
                if len(rows) != len(manifest.cases) or len(rows) != candidate.case_count:
                    raise ImportUnavailable("candidate references unavailable")
                refs = {}
                for position, (row, c) in enumerate(zip(rows, manifest.cases, strict=True)):
                    if row.position != position or row.key != c.key:
                        raise ImportUnavailable("candidate references unavailable")
                    for name, ref in (
                        (
                            c.input_file,
                            ArtifactReference(digest=row.input_digest, bytes=row.input_bytes),
                        ),
                        (
                            c.expected_file,
                            ArtifactReference(digest=row.expected_digest, bytes=row.expected_bytes),
                        ),
                    ):
                        if name in refs and refs[name] != ref:
                            raise ImportUnavailable("candidate references unavailable")
                        refs[name] = ref
                validated = validate_candidate(
                    candidate.manifest, candidate.preview, refs, self.policy
                )
                if (
                    validated.digest != candidate.manifest_digest
                    or preview.candidate_id != candidate.id
                ):
                    raise ImportUnavailable("candidate integrity unavailable")
                await repository.lock_slug(session, manifest.slug)
                problem = await repository.lock_problem(session, manifest.slug)
                actual = problem.active_version_id if problem else None
                if actual != request.expected_active_version_id or (
                    problem and not problem.enabled
                ):
                    raise ImportConflict("active version or availability changed")
                if problem is None:
                    problem = Problem(id=uuid4(), slug=manifest.slug)
                    session.add(problem)
                    await session.flush()
                version_id = uuid4()
                cases = tuple(
                    TestCase(
                        case_id=uuid5(version_id, c.key),
                        input=refs[c.input_file],
                        expected=refs[c.expected_file],
                    )
                    for c in manifest.cases
                )
                admit_version(self.policy, manifest, version_id, problem.id, cases)
                # Candidate FKs protect all referenced ready metadata from GC. The
                # private adapter additionally re-hashes disk bytes without buffering them.
                for ref in sorted(
                    {r.digest: r for r in refs.values()}.values(), key=lambda r: r.digest
                ):
                    await self.artifacts.check_metadata(session, ref)
                    task = asyncio.create_task(asyncio.to_thread(self.artifacts.store.verify, ref))
                    try:
                        await asyncio.shield(task)
                    except BaseException:
                        await task
                        raise
                version = await publish_version(
                    session, problem, manifest, preview, version_id, cases
                )
                op.state, op.published_version_id = "published", version.id
                op.updated_at = await session.scalar(select(func.clock_timestamp()))
                return await self._record(
                    session, principal, request, "publish", digest, problem, version, version.id
                )

    async def create(self, principal, request):
        if self.artifacts is None or self.policy is None or self._publishing.locked():
            raise ImportUnavailable("publication unavailable")
        async with self._publishing, self.transaction(principal) as db:
            digest, replay = await self._replay(db, principal, "publish", request, request.slug)
            if replay:
                return replay
            await repository.lock_slug(db, request.slug)
            if await repository.lock_problem(db, request.slug):
                raise ImportConflict("problem slug already exists")
            problem = Problem(id=uuid4(), slug=request.slug, visibility=request.visibility)
            db.add(problem)
            await db.flush()
            version, cases, names = await direct_version(
                db, problem, request, self.artifacts, self.policy
            )
            await persist_published_version(db, problem, version, cases, names)
            if request.metadata is not None:
                await save_version_metadata(db, version.id, request.metadata)
            return await self._record(
                db, principal, request, "publish", digest, problem, version, version.id
            )

    async def revise(self, principal, problem_id, request):
        if self.artifacts is None or self.policy is None or self._publishing.locked():
            raise ImportUnavailable("publication unavailable")
        async with self._publishing, self.transaction(principal) as session:
            if request.auto_rejudge_scope != "none" and not principal.is_administrator:
                raise MaintenanceDenied("administrator required for automatic rejudge")
            digest, replay = await self._replay(session, principal, "publish", request, problem_id)
            if replay:
                return replay
            problem = await session.get(Problem, problem_id, with_for_update=True)
            if problem is None:
                raise ImportMissing("problem unavailable")
            if (
                not problem.enabled
                or problem.active_version_id != request.expected_active_version_id
            ):
                raise ImportConflict("active version or availability changed")
            previous = await session.get(
                ProblemVersion, problem.active_version_id, with_for_update=True
            )
            if previous is None or previous.published_at is None:
                raise ImportUnavailable("published version unavailable")
            metadata = await session.get(ProblemLearningMetadata, previous.id)
            inherited = project_learning_metadata(previous.id, metadata)
            if inherited.revision != request.expected_metadata_revision:
                raise ImportConflict("learning metadata changed")
            original = await ProblemService._judging_version(session, (previous, problem))
            version_id = uuid4()
            rows = await repository.ordered_cases(session, previous.id)
            weights = previous.oi_case_points or [1] * len(rows)
            retained = {
                row.id: (case, (row.input_name, row.output_name), weight)
                for row, case, weight in zip(rows, original.cases, weights, strict=True)
            }
            requested = request.test_cases or tuple(
                ExistingTestCase(case_id=row.id) for row in rows
            )
            cases, names, points, blobs = author_cases(self.artifacts.store, requested, retained)
            projection = replace(original, version_id=version_id, cases=cases)
            if "io_mode" in request.model_fields_set:
                projection = replace(
                    projection,
                    io_mode=request.io_mode,
                    input_file=request.input_file,
                    output_file=request.output_file,
                )
            projection = configure_judging(
                projection, request, self.policy, self.artifacts.store, blobs
            )
            if request.languages or (
                (
                    projection.io_mode == "file"
                    or projection.checker is not None
                    or projection.judge_case_mode != v2.JudgeCaseMode.ALL
                    or projection.user_extra_files
                    or projection.judge_extra_files
                )
                and projection.judging_schema_version == 1
            ):
                languages = request.languages or tuple(
                    v2.Language(lang) for lang in original.languages
                )
                projection = configure_languages(projection, languages, self.policy)
            projection = configure_run_limits(projection, request, self.policy)
            for blob_digest in sorted(blobs):
                await self.artifacts.put(session, *blobs[blob_digest])
            version = ProblemVersion(
                id=version_id,
                problem_id=problem.id,
                title=request.title.strip(),
                statement=request.statement,
                source=previous.source
                if request.source is None
                else request.source.strip() or None,
                public_samples=[sample.model_dump(mode="json") for sample in request.samples],
                **projection.storage_configuration(),
                comparison=previous.comparison,
                oi_case_points=points if previous.oi_case_points is not None else None,
            )
            await persist_published_version(session, problem, version, cases, names)
            await save_version_metadata(session, version.id, request.metadata, metadata)
            job_id = None
            if request.auto_rejudge_scope != "none":
                job_id = await queue_problem_version_rejudge(
                    session,
                    principal.account_id,
                    problem.id,
                    version.id,
                    request.auto_rejudge_scope,
                )
            return await self._record(
                session,
                principal,
                request,
                "publish",
                digest,
                problem,
                version,
                version.id,
                rejudge_job_id=job_id,
            )

    async def availability(self, principal, problem_id, request, *, enabled):
        action = "restore" if enabled else "disable"
        async with self.transaction(principal) as session:
            digest, replay = await self._replay(session, principal, action, request, problem_id)
            if replay:
                return replay
            problem = await session.get(Problem, problem_id, with_for_update=True)
            if problem is None:
                raise ImportMissing("problem unavailable")
            if (
                problem.active_version_id != request.expected_active_version_id
                or problem.enabled != request.expected_enabled
                or problem.enabled == enabled
            ):
                raise ImportConflict("active version or availability changed")
            version = await session.get(ProblemVersion, problem.active_version_id)
            if version is None or version.published_at is None:
                raise ImportUnavailable("published version unavailable")
            problem.enabled = enabled
            await session.flush()
            return await self._record(session, principal, request, action, digest, problem, version)

    async def put_difficulty_level(self, principal, key, body):
        async with self.transaction(principal) as session:
            if not principal.is_administrator:
                raise MaintenanceDenied("administrator required")
            return await save_difficulty(session, key, body)

    async def learning_metadata(self, principal, version_id, body=None):
        async with self.transaction(principal) as session:
            version = await session.scalar(
                select(ProblemVersion).where(ProblemVersion.id == version_id).with_for_update()
            )
            if version is None:
                raise ImportMissing("problem version unavailable")
            row = await session.get(ProblemLearningMetadata, version_id)
            if body is not None:
                difficulty_key = await select_difficulty_key(session, body, row)
                prerequisites = (
                    list(body.prerequisite_tags)
                    if body.prerequisite_tags is not None
                    else row.prerequisite_tags
                    if row is not None
                    else []
                )
                if row is None:
                    row = ProblemLearningMetadata(
                        problem_version_id=version_id,
                        tags=list(body.tags),
                        prerequisite_tags=prerequisites,
                        difficulty=body.difficulty,
                        difficulty_key=difficulty_key,
                        revision=1,
                    )
                    session.add(row)
                elif (
                    row.tags != list(body.tags)
                    or row.difficulty != body.difficulty
                    or row.difficulty_key != difficulty_key
                    or row.prerequisite_tags != prerequisites
                ):
                    row.tags, row.difficulty = list(body.tags), body.difficulty
                    row.prerequisite_tags = prerequisites
                    row.difficulty_key = difficulty_key
                    row.revision += 1
                await self.audit.record(
                    session,
                    principal.account_id,
                    principal.authorization_version,
                    uuid4(),
                    "learning_metadata_updated",
                    version_id,
                )
                await session.flush()
            return project_learning_metadata(version_id, row)
