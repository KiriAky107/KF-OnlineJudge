"""Platform creates queued evaluations; execution belongs to Coordinator."""

import hashlib
import json
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import select

from kf_oj.contracts.judging_v2 import admit_manifest
from kf_oj.contracts.submissions import CreateSubmission, SubmissionCreated
from kf_oj.infra.artifacts.repository import ArtifactRepository
from kf_oj.infra.messaging.models import Outbox
from kf_oj.infra.redis import RedisServices
from kf_oj.modules.contests.public import (
    contest_uses_oi_scoring,
    require_contest_retry_ip,
    submission_contest,
)
from kf_oj.modules.identity.public import Principal
from kf_oj.modules.problems.public import ProblemPort, ProblemUnavailable
from kf_oj.modules.submissions.admission import (
    Priority,
    check_pending_capacity,
    lock_admission,
    lock_submitter,
    submission_receipt,
)
from kf_oj.modules.submissions.models import Evaluation, Submission
from kf_oj.modules.submissions.public import (
    AdmissionUnavailable,
    IdempotencyConflict,
    JudgeReady,
)


class SubmissionService:
    def __init__(
        self,
        sessions,
        problems: ProblemPort,
        artifacts: ArtifactRepository,
        admission,
        judge_ready: JudgeReady,
        *,
        redis: RedisServices | None = None,
    ):
        self.redis = redis
        self.sessions, self.problems = sessions, problems
        self.judge_ready = judge_ready
        self.artifacts, self.admission = artifacts, admission

    async def create(
        self, principal: Principal, request: CreateSubmission, *, client_ip: str | None = None
    ) -> SubmissionCreated:
        # Validate even trusted non-HTTP callers. No path or argv is accepted.
        request = CreateSubmission.model_validate(
            request.model_dump(exclude={"language"}) | {"language": request.language}
        )
        source = request.source.encode("utf-8")
        reference = self.artifacts.store.reference(source)
        request_fields = [
            str(request.problem_version_id),
            request.language.value,
            reference.digest,
        ]
        if request.contest_key is not None:
            request_fields.append(request.contest_key)
        request_digest = hashlib.sha256(
            json.dumps(request_fields, separators=(",", ":")).encode()
        ).hexdigest()
        ready = self.admission is not None and await self.judge_ready()

        async def replay(session):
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
                return submission_receipt(*existing)

        async with self.sessions.begin() as session:
            await lock_submitter(session, principal.account_id)
            if existing := await replay(session):
                return existing
            now = datetime.now(UTC)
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
            priority = (
                Priority.CONTEST if contest_key is not None and not upsolving else Priority.NORMAL
            )
            await check_pending_capacity(session, principal.account_id, priority=priority)
            submission_id, evaluation_id = uuid4(), uuid4()
            manifest = version.manifest(
                evaluation_id,
                submission_id,
                request.language,
                reference,
                contest_oi=await contest_uses_oi_scoring(session, contest_key)
                if version.checker
                else None,
            )
            admit_manifest(self.admission, manifest, 1)
            if self.redis is not None:
                await self.redis.require_budget(
                    "submission",
                    str(principal.account_id),
                    limit=6,
                    seconds=60,
                )
            # The digest lock protects both the prewrite and the later FK insert from GC.
            # A rollback leaves at most collectible bytes, never a committed reference.
            await self.artifacts.put(session, source, reference)
            await lock_admission(session)
            if existing := await replay(session):
                return existing
            # Problem visibility and the immutable version remain protected by the shared
            # problem lock. Recheck registration, IP and team at the original submission time.
            context = await submission_contest(
                session, principal, request.problem_version_id, request.contest_key, client_ip, now
            )
            if context != (contest_key, upsolving, team_id):
                raise AdmissionUnavailable("problem")
            await check_pending_capacity(session, principal.account_id, priority=priority)
            await self.artifacts.check_metadata(session, reference)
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
                    priority=priority,
                    problem_version_id=version.version_id,
                )
            )
            session.add(Outbox(id=uuid4(), evaluation_id=evaluation_id))
            await session.flush()
            evaluation = await session.get(Evaluation, evaluation_id)
            response = submission_receipt(submission, evaluation)
        # The transaction commit must succeed before any success is returned.
        return response
