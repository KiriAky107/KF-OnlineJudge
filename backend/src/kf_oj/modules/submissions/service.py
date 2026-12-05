"""Platform creates queued evaluations; execution belongs to Coordinator."""

import hashlib
import json
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import func, select, text, update

from kf_oj.contracts.judging import ArtifactReference
from kf_oj.contracts.judging_v2 import Language, admit_manifest
from kf_oj.contracts.submissions import CreateSubmission, SubmissionCreated
from kf_oj.infra.artifacts.models import Artifact
from kf_oj.infra.artifacts.repository import ArtifactRepository
from kf_oj.infra.artifacts.store import ArtifactError
from kf_oj.infra.messaging.models import Outbox
from kf_oj.modules.contests.public import require_contest_retry_ip, submission_contest
from kf_oj.modules.identity.public import AdministrationDenied, AdministrationPort, Principal
from kf_oj.modules.problems.public import ProblemPort, ProblemUnavailable
from kf_oj.modules.submissions.models import Evaluation, SelfTest, Submission
from kf_oj.modules.submissions.public import (
    AdmissionUnavailable,
    IdempotencyConflict,
    JudgeReady,
    RejudgeConflict,
    SubmissionBusy,
    SubmissionUnavailable,
)

_PENDING = ("queued", "claimed", "compiling", "running", "cancelling")


class SubmissionService:
    def __init__(
        self,
        sessions,
        problems: ProblemPort,
        artifacts: ArtifactRepository,
        admission,
        judge_ready: JudgeReady,
        administration: AdministrationPort | None = None,
    ):
        self.sessions, self.problems = sessions, problems
        self.judge_ready = judge_ready
        self.artifacts, self.admission = artifacts, admission
        self.administration = administration

    @staticmethod
    def _response(submission, evaluation):
        return SubmissionCreated(
            submission_id=submission.id,
            evaluation_id=evaluation.id,
            problem_version_id=submission.problem_version_id,
            language=submission.language,
            state=evaluation.state,
            created_at=submission.created_at,
            contest_key=submission.contest_key,
            team_id=submission.team_id,
            upsolving=submission.upsolving,
        )

    async def create(
        self, principal: Principal, request: CreateSubmission, *, client_ip: str | None = None
    ) -> SubmissionCreated:
        # Validate even trusted non-HTTP callers. No path or argv is accepted.
        request = CreateSubmission.model_validate(
            request.model_dump(exclude={"language"}) | {"language": request.language}
        )
        source = request.source.encode("utf-8")
        request_fields = [
            str(request.problem_version_id),
            request.language.value,
            hashlib.sha256(source).hexdigest(),
        ]
        if request.contest_key is not None:
            request_fields.append(request.contest_key)
        request_digest = hashlib.sha256(
            json.dumps(request_fields, separators=(",", ":")).encode()
        ).hexdigest()
        ready = self.admission is not None and await self.judge_ready()
        async with self.sessions.begin() as session:
            # Bounded pending capacity and per-account idempotency serialize across API processes.
            # Two-key namespace is separate from artifact/slug advisory locks.
            await session.execute(text("SELECT pg_advisory_xact_lock(1262907470, 0)"))
            existing = (
                await session.execute(
                    select(Submission, Evaluation)
                    .join(Evaluation, Evaluation.submission_id == Submission.id)
                    .where(
                        Submission.account_id == principal.account_id,
                        Submission.idempotency_key == request.idempotency_key,
                        Evaluation.rejudge_operation_id.is_(None),
                    )
                )
            ).one_or_none()
            now = datetime.now(UTC)
            if existing is not None:
                await require_contest_retry_ip(
                    session, existing[0].contest_key, principal, client_ip, now
                )
                if existing[0].request_digest != request_digest:
                    raise IdempotencyConflict("idempotency key belongs to another request")
                return self._response(*existing)
            contest_key, upsolving, team_id = await submission_contest(
                session, principal, request.problem_version_id, request.contest_key, client_ip, now
            )
            if self.admission is None:
                raise AdmissionUnavailable("judge")
            contest_access = {"contest": True} if contest_key is not None else {}
            try:
                version = await self.problems.for_submission(
                    session,
                    request.problem_version_id,
                    account_id=principal.account_id,
                    **contest_access,
                )
            except ProblemUnavailable:
                raise AdmissionUnavailable("problem") from None
            if request.language not in version.languages:
                raise AdmissionUnavailable("language")
            if not ready:
                raise AdmissionUnavailable("judge")
            await self._check_pending_capacity(session, principal.account_id)
            # Bytes fsync before metadata/ref transaction. Rollback may leave collectable bytes,
            # but cannot leave an evaluation that refers to non-durable bytes.
            reference = await self.artifacts.put(session, source)
            submission_id, evaluation_id = uuid4(), uuid4()
            manifest = version.manifest(evaluation_id, submission_id, request.language, reference)
            admit_manifest(self.admission, manifest, 1)
            submission = Submission(
                id=submission_id,
                account_id=principal.account_id,
                problem_id=version.problem_id,
                problem_version_id=version.version_id,
                language=request.language.value,
                source_digest=reference.digest,
                idempotency_key=request.idempotency_key,
                request_digest=request_digest,
                contest_key=contest_key,
                team_id=team_id,
                upsolving=upsolving,
                created_at=now,
            )
            session.add(submission)
            await session.flush()
            await session.execute(
                Evaluation.__table__.insert().values(
                    id=evaluation_id,
                    submission_id=submission_id,
                    problem_version_id=version.version_id,
                )
            )
            session.add(Outbox(id=uuid4(), evaluation_id=evaluation_id))
            await session.flush()
            evaluation = await session.get(Evaluation, evaluation_id)
            response = self._response(submission, evaluation)
        # The transaction commit must succeed before any success is returned.
        return response

    @staticmethod
    async def _check_pending_capacity(session, account_id: UUID) -> None:
        total = await session.scalar(
            select(func.count()).select_from(Evaluation).where(Evaluation.state.in_(_PENDING))
        )
        owned = await session.scalar(
            select(func.count())
            .select_from(Submission)
            .join(Evaluation, Evaluation.submission_id == Submission.id)
            .where(Submission.account_id == account_id, Evaluation.state.in_(_PENDING))
        )
        owned_self = await session.scalar(
            select(func.count())
            .select_from(SelfTest)
            .join(Evaluation, Evaluation.self_test_id == SelfTest.id)
            .where(SelfTest.account_id == account_id, Evaluation.state.in_(_PENDING))
        )
        if owned + owned_self >= 8:
            raise SubmissionBusy("account pending submission capacity exhausted")
        if total >= 64:
            raise SubmissionBusy("pending submission capacity exhausted")

    async def rejudge(
        self, principal: Principal, submission_id: UUID, operation_id: UUID
    ) -> SubmissionCreated:
        if self.administration is None:
            raise AdministrationDenied("administrator required")
        async with self.sessions.begin() as session:
            await self.administration.require_administrator(session, principal)
            await session.execute(text("SELECT pg_advisory_xact_lock(1262907470, 0)"))
            submission = await session.get(Submission, submission_id)
            if submission is None:
                raise SubmissionUnavailable("submission unavailable")
            existing = await session.scalar(
                select(Evaluation).where(
                    Evaluation.submission_id == submission_id,
                    Evaluation.rejudge_operation_id == operation_id,
                )
            )
            if existing is not None:
                if existing.rejudge_actor_id != principal.account_id:
                    raise RejudgeConflict("rejudge operation belongs to another administrator")
                return self._response(submission, existing)
            if self.admission is None:
                raise AdmissionUnavailable("judge")
            current = await session.scalar(
                select(Evaluation)
                .where(Evaluation.submission_id == submission_id, Evaluation.is_current)
                .with_for_update()
            )
            if current is None:
                raise SubmissionUnavailable("submission unavailable")
            if current.state in _PENDING:
                raise RejudgeConflict("current evaluation is not terminal")
            await self._check_pending_capacity(session, submission.account_id)
            try:
                version = await self.problems.for_accepted_execution(
                    session, submission.problem_version_id
                )
            except ProblemUnavailable:
                raise AdmissionUnavailable("problem") from None
            language = Language(submission.language)
            if language not in version.languages:
                raise AdmissionUnavailable("language")
            source = await session.get(Artifact, submission.source_digest)
            if source is None or source.state != "ready":
                raise ArtifactError("source metadata unavailable")
            reference = ArtifactReference(digest=source.digest, bytes=source.bytes)
            evaluation_id = uuid4()
            admit_manifest(
                self.admission,
                version.manifest(evaluation_id, submission_id, language, reference),
                1,
            )
            await session.execute(
                update(Evaluation).where(Evaluation.id == current.id).values(is_current=False)
            )
            await session.execute(
                Evaluation.__table__.insert().values(
                    id=evaluation_id,
                    submission_id=submission_id,
                    problem_version_id=submission.problem_version_id,
                    rejudge_actor_id=principal.account_id,
                    rejudge_operation_id=operation_id,
                )
            )
            session.add(Outbox(id=uuid4(), evaluation_id=evaluation_id))
            await session.flush()
            evaluation = await session.get(Evaluation, evaluation_id)
            response = self._response(submission, evaluation)
        return response
