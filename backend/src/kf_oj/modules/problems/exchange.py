"""Administrator-only previews and atomic publication of approved package entries."""

import asyncio
import hashlib
import hmac
import re
import tempfile
import time
from collections import Counter
from contextlib import asynccontextmanager
from uuid import uuid4

from sqlalchemy import select, text

from kf_oj.contracts import judging_v2 as v2
from kf_oj.contracts.judging import TestCase
from kf_oj.contracts.problem_exchange import (
    MAX_EXCHANGE_BYTES,
    ExchangeImportReceipt,
    ExchangePreview,
    ExchangeProblemPreview,
)
from kf_oj.contracts.problem_io import ProblemIO
from kf_oj.contracts.problem_learning import LearningMetadataUpdate
from kf_oj.contracts.problems import PublicSample
from kf_oj.modules.identity.public import AdministrationPort
from kf_oj.modules.operations.public import MaintenanceAuditPort
from kf_oj.modules.problems import repository
from kf_oj.modules.problems.authoring import (
    configure_judging,
    configure_languages,
    configure_run_budget,
)
from kf_oj.modules.problems.exchange_format import (
    CASE_FILE_BYTES,
    PROBLEM_BYTES,
    SAMPLE_BYTES,
    ExchangeError,
    ExchangeProblem,
    display_budget,
)
from kf_oj.modules.problems.exchange_fps import read_fps, write_fps
from kf_oj.modules.problems.exchange_zip import read_zip, write_hoj
from kf_oj.modules.problems.imports import ImportConflict, ImportMissing, ImportUnavailable
from kf_oj.modules.problems.learning_models import ProblemLearningMetadata
from kf_oj.modules.problems.maintenance import save_version_metadata
from kf_oj.modules.problems.models import Problem, ProblemVersion
from kf_oj.modules.problems.public import JudgingVersion
from kf_oj.modules.problems.publication import admit_version, persist_published_version
from kf_oj.modules.problems.service import ProblemService
from kf_oj.modules.problems.test_files import TestDataError, decode, encode

PREVIEW_SECONDS = 600
ZIP_SIGNATURE = b"PK\x03\x04"
TOKEN = re.compile(r"([0-9]{1,12})\.([0-9a-f]{1,13})\.([a-f0-9]{64})")


def _signature(principal, digest, fields):
    message = (
        f"problem-exchange:{principal.account_id}:{principal.authorization_version}:"
        f"{digest}:{fields}"
    )
    return hmac.digest(
        bytes.fromhex(principal.session_token_hash), message.encode(), "sha256"
    ).hex()


def _issue_preview(principal, digest, approved):
    mask = sum(1 << index for index in approved)
    fields = f"{int(time.time()) + PREVIEW_SECONDS}.{mask:x}"
    return f"{fields}.{_signature(principal, digest, fields)}"


def _verify_preview(principal, digest, token):
    match = TOKEN.fullmatch(token)
    if match is None:
        raise ExchangeError("problem exchange preview expired or changed")
    expires, mask, signature = match.groups()
    expected = _signature(principal, digest, f"{expires}.{mask}")
    if int(expires) <= time.time() or not hmac.compare_digest(signature, expected):
        raise ExchangeError("problem exchange preview expired or changed")
    return int(mask, 16)


async def _bounded_thread(call, *args):
    task = asyncio.create_task(asyncio.to_thread(call, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


def _decode(payload):
    if not 1 <= len(payload) <= MAX_EXCHANGE_BYTES:
        raise ExchangeError("problem exchange size limit")
    try:
        return read_zip(payload) if payload.startswith(ZIP_SIGNATURE) else read_fps(payload)
    except ExchangeError:
        raise
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise ExchangeError("problem exchange fields invalid") from None


class ProblemExchange:
    def __init__(
        self, sessions, identity: AdministrationPort, audit: MaintenanceAuditPort, artifacts, policy
    ):
        self.sessions = sessions
        self.identity = identity
        self.audit = audit
        self.artifacts = artifacts
        self.policy = policy
        self.slots = asyncio.Semaphore(2)

    @asynccontextmanager
    async def transaction(self, principal):
        async with self.sessions.begin() as session:
            await session.execute(text("SET LOCAL statement_timeout='5s'"))
            await session.execute(text("SET LOCAL lock_timeout='2s'"))
            await self.identity.require_administrator(session, principal)
            yield session

    @asynccontextmanager
    async def capacity(self, *, importing=False):
        if self.artifacts is None or (importing and self.policy is None) or self.slots.locked():
            raise ImportUnavailable("problem exchange unavailable")
        async with self.slots:
            yield

    def _prepare(self, item):
        blobs = {}
        cases = []
        for pair in item.cases:
            refs = [self.artifacts.store.reference(raw) for raw in pair]
            blobs.update((ref.digest, (raw, ref)) for raw, ref in zip(pair, refs, strict=True))
            cases.append(TestCase(case_id=uuid4(), input=refs[0], expected=refs[1]))
        version_id, problem_id = uuid4(), uuid4()
        if item.manifest is not None:
            try:
                return (
                    admit_version(self.policy, item.manifest, version_id, problem_id, tuple(cases)),
                    blobs,
                )
            except ValueError:
                raise ExchangeError("problem exchange limits rejected by judge policy") from None

        multi = (
            self.policy.multi_runtime
            if isinstance(self.policy, v2.AdmissionRegistry)
            else self.policy
        )
        supported = (
            tuple(cap.language for cap in multi.capabilities)
            if isinstance(multi, v2.AdmissionPolicy)
            else (v2.Language.C17, v2.Language.CPP20)
        )
        version = JudgingVersion(
            version_id,
            problem_id,
            (),
            None,
            None,
            None,
            None,
            tuple(cases),
            io_mode=item.io.io_mode,
            input_file=item.io.input_file,
            output_file=item.io.output_file,
            weighted_cases=item.oi_points is not None,
        )
        try:
            version = configure_judging(
                version, item.checker_settings(), self.policy, self.artifacts.store, blobs
            )
        except TestDataError as error:
            raise ExchangeError(str(error)) from None

        def configure(languages):
            return configure_run_budget(
                configure_languages(version, languages, self.policy),
                item.time_limit_ms * 1000,
                item.memory_limit_bytes,
                self.policy,
            )

        compatible = []
        for language in supported:
            if item.languages is not None and language not in item.languages:
                continue
            try:
                configure((language,))
            except ValueError:
                # For example, a small native memory budget cannot start a JVM.
                continue
            compatible.append(language)
        if not compatible:
            raise ExchangeError("problem exchange limits rejected by judge policy")
        version = configure(tuple(compatible))
        return version, blobs

    async def preview(self, principal, upload):
        async with self.capacity(importing=True):
            payload = await upload()
            kind, items = await _bounded_thread(_decode, payload)
            slugs = Counter(item.slug for item in items)
            async with self.transaction(principal) as db:
                existing = set(
                    await db.scalars(select(Problem.slug).where(Problem.slug.in_(slugs)))
                )
            approved = []
            previews = []
            for index, item in enumerate(items):
                conflict = "duplicate" if slugs[item.slug] > 1 else None
                if conflict is None and item.slug in existing:
                    conflict = "existing"
                if conflict is None:
                    await _bounded_thread(self._prepare, item)
                    approved.append(index)
                previews.append(
                    ExchangeProblemPreview(
                        slug=item.slug,
                        title=item.title,
                        time_limit_ms=item.time_limit_ms,
                        memory_limit_bytes=item.memory_limit_bytes,
                        case_count=len(item.cases),
                        tags=item.tags,
                        conflict=conflict,
                        judge_mode=item.checker_settings().judge_mode,
                    )
                )
            return ExchangePreview(
                format=kind,
                problems=tuple(previews),
                preview_token=_issue_preview(
                    principal, hashlib.sha256(payload).hexdigest(), approved
                )
                if approved
                else None,
            )

    async def confirm(self, principal, upload, token, visibility):
        async with self.capacity(importing=True):
            payload = await upload()
            mask = _verify_preview(principal, hashlib.sha256(payload).hexdigest(), token)
            _, items = await _bounded_thread(_decode, payload)
            accepted = [item for index, item in enumerate(items) if mask & (1 << index)]
            if not accepted or mask >> len(items):
                raise ExchangeError("problem exchange preview expired or changed")
            prepared, blobs = [], {}
            for item in accepted:
                projection, data = await _bounded_thread(self._prepare, item)
                prepared.append((item, projection))
                blobs.update(data)
            async with self.transaction(principal) as db:
                # Lock slugs and digests in a stable order across simultaneous batches.
                for slug in sorted(item.slug for item in accepted):
                    await repository.lock_slug(db, slug)
                    if await repository.lock_problem(db, slug):
                        raise ImportConflict("problem slug appeared after preview")
                for digest in sorted(blobs):
                    await self.artifacts.put(db, *blobs[digest])
                for item, projection in prepared:
                    problem = Problem(
                        id=projection.problem_id,
                        slug=item.slug,
                        visibility="hidden" if visibility == "private" else visibility,
                    )
                    db.add(problem)
                    await db.flush()
                    version = ProblemVersion(
                        id=projection.version_id,
                        problem_id=problem.id,
                        title=item.title,
                        statement=item.statement,
                        source=item.source,
                        comparison="exact_bytes",
                        public_samples=[
                            PublicSample(input=encode(i), output=encode(o)).model_dump()
                            for i, o in item.samples
                        ],
                        oi_case_points=list(item.oi_points) if item.oi_points else None,
                        **projection.storage_configuration(),
                    )
                    names = item.case_names or tuple(
                        (f"{index}.in", f"{index}.out")
                        for index in range(1, len(projection.cases) + 1)
                    )
                    await persist_published_version(db, problem, version, projection.cases, names)
                    if item.tags:
                        await save_version_metadata(
                            db, version.id, LearningMetadataUpdate(tags=item.tags, difficulty=None)
                        )
                    await self.audit.record(
                        db,
                        principal.account_id,
                        principal.authorization_version,
                        uuid4(),
                        "published",
                        version.id,
                    )
            return ExchangeImportReceipt(slugs=tuple(item.slug for item in accepted))

    async def export(self, principal, request):
        async with self.capacity():
            items = []
            total = 0
            async with self.transaction(principal) as db:
                for problem_id in request.problem_ids:
                    problem = await db.get(Problem, problem_id)
                    if problem is None or problem.active_version_id is None:
                        raise ImportMissing("published problem unavailable")
                    row = await repository.published_version(db, problem.active_version_id)
                    if row is None:
                        raise ImportMissing("published problem unavailable")
                    version = row[0]
                    projection = await ProblemService._judging_version(db, row)
                    if request.format != "hoj" and (
                        projection.judge_mode != v2.JudgeMode.STANDARD
                        or projection.judge_case_mode != v2.JudgeCaseMode.ALL
                        or projection.user_extra_files
                        or projection.judge_extra_files
                        or projection.code_templates
                    ):
                        raise ExchangeError("Exporting this judging configuration requires HOJ ZIP")
                    checker_source = None
                    if projection.checker is not None:
                        checker_source = (
                            await self.artifacts.read(db, projection.checker.source)
                        ).decode("utf-8")
                    case_refs = tuple((c.input, c.expected) for c in projection.cases)
                    size = sum(ref.bytes for pair in case_refs for ref in pair)
                    public_samples = tuple(
                        PublicSample.model_validate(value) for value in version.public_samples
                    )
                    samples = tuple(
                        (decode(sample.input, SAMPLE_BYTES), decode(sample.output, SAMPLE_BYTES))
                        for sample in public_samples
                    )
                    total += (
                        size
                        + len(version.statement.encode())
                        + sum(len(blob) for pair in samples for blob in pair)
                        + (projection.checker.source.bytes if projection.checker else 0)
                    )
                    if (
                        total > MAX_EXCHANGE_BYTES
                        or size > PROBLEM_BYTES
                        or any(ref.bytes > CASE_FILE_BYTES for pair in case_refs for ref in pair)
                    ):
                        raise ExchangeError("problem exchange size limit")
                    data = []
                    for i, o in case_refs:
                        data.append(
                            (await self.artifacts.read(db, i), await self.artifacts.read(db, o))
                        )
                    metadata = await db.get(ProblemLearningMetadata, version.id)
                    limits = (
                        (projection.run_limits,)
                        if projection.run_limits
                        else tuple(
                            config.run_limits for config in projection.language_configurations
                        )
                    )
                    ms, memory = display_budget(limits)
                    items.append(
                        ExchangeProblem(
                            slug=problem.slug,
                            title=version.title,
                            statement=version.statement,
                            time_limit_ms=ms,
                            memory_limit_bytes=memory,
                            cases=tuple(data),
                            samples=samples,
                            source=version.source,
                            tags=tuple(metadata.tags) if metadata else (),
                            io=ProblemIO(
                                io_mode=version.io_mode,
                                input_file=version.input_file,
                                output_file=version.output_file,
                            ),
                            languages=tuple(v2.Language(lang) for lang in projection.languages),
                            oi_points=tuple(version.oi_case_points)
                            if version.oi_case_points
                            else None,
                            visibility=problem.visibility,
                            judge_mode=projection.judge_mode,
                            judge_case_mode=projection.judge_case_mode,
                            user_extra_files=projection.user_extra_files,
                            judge_extra_files=projection.judge_extra_files,
                            code_templates=projection.code_templates,
                            checker_source=checker_source,
                            checker_score_unit=version.checker_score_unit,
                            checker_time_limit_ms=version.checker_time_limit_ms
                            if checker_source
                            else None,
                            checker_memory_limit_mb=version.checker_memory_limit_mb
                            if checker_source
                            else None,
                        )
                    )
            file = tempfile.TemporaryFile()
            try:
                await _bounded_thread(
                    write_hoj if request.format == "hoj" else write_fps, file, items
                )
                file.seek(0)
                return file
            except BaseException:
                file.close()
                raise
