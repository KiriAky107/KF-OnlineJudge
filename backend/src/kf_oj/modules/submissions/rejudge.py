"""Administrator rejudge jobs and bounded admission through the ordinary Outbox."""

from collections import Counter
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import and_, exists, func, insert, literal, or_, select, update
from sqlalchemy.orm import aliased, load_only

from kf_oj.contracts.judge_state import RETRYABLE_FAILURES
from kf_oj.contracts.judging import ArtifactReference, Verdict
from kf_oj.contracts.judging_v2 import Language, admit_manifest
from kf_oj.contracts.rejudge import (
    RejudgeFilters,
    RejudgeJobPage,
    RejudgeJobView,
    RejudgePreview,
    RejudgeSample,
    SystemErrorRejudgeSettings,
)
from kf_oj.infra.artifacts.models import Artifact
from kf_oj.infra.artifacts.store import ArtifactError
from kf_oj.infra.messaging.models import Outbox
from kf_oj.modules.contests.public import (
    contest_is_settled,
    contest_uses_oi_scoring,
    lock_rating_settlement,
)
from kf_oj.modules.identity.public import submission_account_names
from kf_oj.modules.problems.public import ProblemUnavailable, rejudge_version_revision
from kf_oj.modules.submissions.admission import (
    PENDING,
    TERMINAL,
    Priority,
    check_pending_capacity,
    lock_admission,
    submission_receipt,
)
from kf_oj.modules.submissions.models import Evaluation, Submission
from kf_oj.modules.submissions.public import (
    AdmissionUnavailable,
    RejudgeConflict,
    SubmissionBusy,
    SubmissionUnavailable,
)
from kf_oj.modules.submissions.rejudge_models import RejudgeJob, RejudgeSettings, RejudgeTarget

BATCH_SIZE = 8
SYSTEM_ERROR_DELAY = timedelta(seconds=10)

_CURRENT = and_(Evaluation.submission_id == Submission.id, Evaluation.is_current)
_OFFICIAL = and_(Submission.contest_key.is_not(None), ~Submission.upsolving)
_REJUDGEABLE = or_(~_OFFICIAL, ~contest_is_settled(Submission.contest_key))
_WAITING = and_(RejudgeTarget.evaluation_id.is_(None), ~RejudgeTarget.skipped)
_DISPATCHABLE = and_(
    RejudgeJob.status.in_(("queued", "running")),
    RejudgeJob.enqueued_count + RejudgeJob.skipped_count < RejudgeJob.total_count,
)


async def settlement_blocker(session, key):
    official = select(Submission.id).where(Submission.contest_key == key, ~Submission.upsolving)
    # The submission's composite FK binds its original version to the contest problem.
    drift = official.join(Evaluation, _CURRENT).where(
        Evaluation.problem_version_id != Submission.problem_version_id
    )
    if await session.scalar(select(drift.exists())):
        return "official evaluation version differs from contest problem"
    # Once dispatched, Board.pending sees the new current evaluation even for cancelled jobs.
    waiting = (
        official.join(RejudgeTarget, RejudgeTarget.submission_id == Submission.id)
        .join(RejudgeJob, RejudgeJob.id == RejudgeTarget.job_id)
        .where(_WAITING, RejudgeJob.status.in_(("queued", "running")))
    )
    if await session.scalar(select(waiting.exists())):
        return "official rejudges are pending"
    return None


def _matching(filters, *, scope=None):
    query = select(Submission.id, Evaluation.id).join(Evaluation, _CURRENT)
    query = query.where(~_OFFICIAL if scope is not None else _REJUDGEABLE)
    if scope != "all":
        query = query.where(Evaluation.state.in_(TERMINAL))
    if filters.problem_id is not None:
        query = query.where(Submission.problem_id == filters.problem_id)
    if filters.contest_id is not None:
        query = query.where(Submission.contest_key == filters.contest_id)
    if filters.verdicts:
        query = query.where(Evaluation.verdict.in_(filters.verdicts))
    if filters.submission_ids:
        query = query.where(Submission.id.in_(filters.submission_ids))
    if filters.submitted_from is not None:
        query = query.where(Submission.created_at >= filters.submitted_from)
    if filters.submitted_before is not None:
        query = query.where(Submission.created_at < filters.submitted_before)
    if scope == "non_accepted_only":
        query = query.where(Evaluation.verdict.is_distinct_from(Verdict.ACCEPTED))
    return query


async def _new_job(
    session,
    trigger,
    filters,
    *,
    job_id=None,
    actor=None,
    reason="",
    target=None,
    scope=None,
    system_submission_id=None,
    total=0,
):
    now = await session.scalar(select(func.clock_timestamp()))
    job = RejudgeJob(
        id=job_id or uuid4(),
        trigger=trigger,
        filters=filters.model_dump(mode="json"),
        target_version_id=target,
        scope=scope,
        system_submission_id=system_submission_id,
        created_by=actor,
        reason=reason,
        total_count=total,
        enqueued_count=0,
        completed_count=0,
        skipped_count=0,
        status="queued",
        created_at=now,
        dispatch_after=now,
    )
    session.add(job)
    await session.flush()
    return job


async def _snapshot(session, job, filters):
    result = await session.execute(
        insert(RejudgeTarget.__table__).from_select(
            ["job_id", "submission_id", "original_evaluation_id"],
            _matching(filters, scope=job.scope).with_only_columns(
                literal(job.id), Submission.id, Evaluation.id
            ),
        )
    )
    job.total_count = result.rowcount
    if not job.total_count:
        job.status = "completed"


async def create_problem_version_rejudge(session, actor, problem_id, version_id, scope):
    filters = RejudgeFilters(
        problem_id=problem_id, verdicts=(Verdict.ACCEPTED,) if scope == "accepted_only" else ()
    )
    job = await _new_job(
        session, "auto_problem_version", filters, actor=actor, target=version_id, scope=scope
    )
    await _snapshot(session, job, filters)
    return job.id


def _view(job, names):
    return RejudgeJobView(
        id=job.id,
        trigger=job.trigger,
        filters=RejudgeFilters.model_validate(job.filters),
        target_version_id=job.target_version_id,
        scope=job.scope,
        total_count=job.total_count,
        enqueued_count=job.enqueued_count,
        completed_count=job.completed_count,
        skipped_count=job.skipped_count,
        created_by=job.created_by,
        operator=names.get(job.created_by),
        reason=job.reason,
        status=job.status,
        created_at=job.created_at,
    )


def _settings(row):
    return SystemErrorRejudgeSettings(
        enabled=row.enabled, updated_by=row.updated_by, updated_at=row.updated_at
    )


def _advance(job):
    if job.status != "cancelled":
        if job.completed_count + job.skipped_count == job.total_count:
            job.status = "completed"
        elif job.enqueued_count or job.skipped_count:
            job.status = "running"


class RejudgeService:
    def __init__(self, sessions, problems, admission, administration=None):
        self.sessions = sessions
        self.problems = problems
        self.admission = admission
        self.administration = administration

    async def preview(self, principal, filters):
        async with self.sessions.begin() as session:
            await self.administration.require_administrator(session, principal)
            matches = _matching(filters).with_only_columns(
                Submission.id,
                Submission.problem_id,
                Submission.contest_key,
                Evaluation.verdict,
                Submission.created_at,
                func.count().over(),
            )
            rows = (
                await session.execute(
                    matches.order_by(Submission.created_at.desc(), Submission.id.desc()).limit(10)
                )
            ).all()
            return RejudgePreview(
                total_count=rows[0][5] if rows else 0,
                samples=tuple(
                    RejudgeSample(
                        submission_id=sid,
                        problem_id=pid,
                        contest_id=contest,
                        verdict=verdict,
                        submitted_at=at,
                    )
                    for sid, pid, contest, verdict, at, _ in rows
                ),
            )

    async def create(self, principal, request):
        async with self.sessions.begin() as session:
            await self.administration.require_administrator(session, principal)
            await lock_rating_settlement(session, shared=True)
            await lock_admission(session)
            existing = await session.get(RejudgeJob, request.operation_id)
            if existing is not None:
                if (
                    existing.trigger != "manual_batch"
                    or existing.created_by != principal.account_id
                    or existing.filters != request.filters.model_dump(mode="json")
                    or existing.reason != request.reason
                    or existing.total_count != request.expected_total
                ):
                    raise RejudgeConflict("rejudge operation already bound")
                return _view(existing, {principal.account_id: principal.username})
            self._require_admission()
            job = await _new_job(
                session,
                "manual_batch",
                request.filters,
                job_id=request.operation_id,
                actor=principal.account_id,
                reason=request.reason,
            )
            await _snapshot(session, job, request.filters)
            if job.total_count != request.expected_total:
                raise RejudgeConflict("rejudge preview changed")
            return _view(job, {principal.account_id: principal.username})

    async def page(self, principal, before, limit):
        async with self.sessions.begin() as session:
            await self.administration.require_administrator(session, principal)
            query = select(RejudgeJob)
            if before is not None:
                anchor = await self._get(session, before)
                query = query.where(
                    or_(
                        RejudgeJob.created_at < anchor.created_at,
                        and_(RejudgeJob.created_at == anchor.created_at, RejudgeJob.id < anchor.id),
                    )
                )
            rows = (
                await session.scalars(
                    query.order_by(RejudgeJob.created_at.desc(), RejudgeJob.id.desc()).limit(
                        limit + 1
                    )
                )
            ).all()
            visible = rows[:limit]
            names = await submission_account_names(
                session, {job.created_by for job in visible if job.created_by is not None}
            )
            return RejudgeJobPage(
                items=tuple(_view(job, names) for job in visible),
                next_before=visible[-1].id if len(rows) > limit else None,
            )

    @staticmethod
    async def _get(session, job_id):
        job = await session.get(RejudgeJob, job_id)
        if job is None:
            raise SubmissionUnavailable("rejudge job unavailable")
        return job

    async def detail(self, principal, job_id, *, cancel=False):
        async with self.sessions.begin() as session:
            await self.administration.require_administrator(session, principal)
            if cancel:
                await lock_admission(session)
            job = await self._get(session, job_id)
            if cancel and job.status in ("queued", "running"):
                if job.enqueued_count + job.skipped_count < job.total_count:
                    job.status = "cancelled"
            names = (
                await submission_account_names(session, {job.created_by}) if job.created_by else {}
            )
            return _view(job, names)

    async def settings(self, principal, enabled=None):
        async with self.sessions.begin() as session:
            await self.administration.require_administrator(session, principal)
            if enabled is not None:
                await lock_admission(session)
            row = await session.get(RejudgeSettings, 1)
            if enabled is not None and row.enabled != enabled:
                if enabled:
                    self._require_admission()
                row.enabled = enabled
                row.updated_by = principal.account_id
                row.updated_at = await session.scalar(select(func.clock_timestamp()))
                if not enabled:
                    await session.execute(
                        update(RejudgeJob)
                        .where(_DISPATCHABLE, RejudgeJob.trigger == "auto_system_error")
                        .values(status="cancelled")
                    )
            return _settings(row)

    def _require_admission(self):
        if self.admission is None:
            raise AdmissionUnavailable("judge")

    async def single(self, principal, submission_id, request):
        async with self.sessions.begin() as session:
            await self.administration.require_administrator(session, principal)
            await lock_rating_settlement(session, shared=True)
            await lock_admission(session)
            submission = await session.get(Submission, submission_id)
            if submission is None:
                raise SubmissionUnavailable("submission unavailable")
            existing = await session.scalar(
                select(Evaluation).where(
                    Evaluation.submission_id == submission_id,
                    Evaluation.rejudge_operation_id == request.operation_id,
                )
            )
            if existing is not None:
                if existing.rejudge_actor_id != principal.account_id:
                    raise RejudgeConflict("rejudge operation belongs to another administrator")
                recorded = await session.scalar(
                    select(RejudgeJob)
                    .join(RejudgeTarget)
                    .where(RejudgeTarget.evaluation_id == existing.id)
                )
                if recorded and (
                    recorded.trigger != "manual_single" or recorded.reason != request.reason
                ):
                    raise RejudgeConflict("rejudge operation already bound")
                return submission_receipt(submission, existing)
            self._require_admission()
            current = await session.scalar(
                select(Evaluation)
                .where(Evaluation.submission_id == submission_id, Evaluation.is_current)
                .with_for_update()
            )
            if current is None:
                raise SubmissionUnavailable("submission unavailable")
            if current.state not in TERMINAL:
                raise RejudgeConflict("current evaluation is not terminal")
            job = await _new_job(
                session,
                "manual_single",
                RejudgeFilters(submission_ids=(submission.id,)),
                actor=principal.account_id,
                reason=request.reason,
                total=1,
            )
            target = RejudgeTarget(
                job_id=job.id, submission_id=submission.id, original_evaluation_id=current.id
            )
            session.add(target)
            await self._enqueue(session, job, target, submission, current, request.operation_id)
            return submission_receipt(
                submission, await session.get(Evaluation, target.evaluation_id)
            )

    async def _enqueue(self, session, job, target, submission, current, operation_id):
        version_id = job.target_version_id or current.problem_version_id
        if submission.contest_key is not None and not submission.upsolving:
            if job.target_version_id is not None or await session.scalar(
                select(contest_is_settled(submission.contest_key))
            ):
                raise RejudgeConflict("official result is protected")
            version_id = submission.problem_version_id
        await check_pending_capacity(session, submission.account_id)
        try:
            version = await self.problems.for_accepted_execution(session, version_id)
        except ProblemUnavailable:
            raise AdmissionUnavailable("problem") from None
        language = Language(submission.language)
        if language not in version.languages:
            raise AdmissionUnavailable("language")
        source = await session.get(Artifact, submission.source_digest)
        if source is None or source.state != "ready":
            raise ArtifactError("source metadata unavailable")
        evaluation_id = uuid4()
        reference = ArtifactReference(digest=source.digest, bytes=source.bytes)
        admit_manifest(
            self.admission,
            version.manifest(
                evaluation_id,
                submission.id,
                language,
                reference,
                contest_oi=await contest_uses_oi_scoring(session, submission.contest_key)
                if version.checker
                else None,
            ),
            1,
        )
        # The coordinator owns execution state. This transaction only replaces the current
        # pointer after its prior evaluation is terminal and creates a fresh queued record.
        await session.execute(
            update(Evaluation).where(Evaluation.id == current.id).values(is_current=False)
        )
        await session.execute(
            Evaluation.__table__.insert().values(
                id=evaluation_id,
                submission_id=submission.id,
                problem_version_id=version_id,
                rejudge_actor_id=job.created_by,
                rejudge_operation_id=operation_id,
                priority=Priority.REJUDGE,
                max_attempts=1 if job.trigger == "auto_system_error" else 3,
            )
        )
        await session.execute(
            Outbox.__table__.insert().values(id=uuid4(), evaluation_id=evaluation_id)
        )
        target.evaluation_id = evaluation_id
        job.enqueued_count += 1
        _advance(job)
        await session.flush()

    @staticmethod
    async def _complete(session):
        targets = (
            await session.scalars(
                select(RejudgeTarget)
                .join(Evaluation, Evaluation.id == RejudgeTarget.evaluation_id)
                .where(~RejudgeTarget.finished, Evaluation.state.in_(TERMINAL))
                .limit(128)
            )
        ).all()
        for item in targets:
            item.finished = True
        for job_id, count in Counter(item.job_id for item in targets).items():
            job = await session.get(RejudgeJob, job_id)
            job.completed_count += count
            _advance(job)

    @staticmethod
    async def _schedule_system_errors(session, now):
        setting = await session.get(RejudgeSettings, 1)
        if not setting.enabled:
            return
        compensated = aliased(RejudgeJob)
        rows = (
            await session.execute(
                select(Evaluation.submission_id, Evaluation.id)
                .join(Submission, Submission.id == Evaluation.submission_id)
                .where(
                    _REJUDGEABLE,
                    Evaluation.is_current,
                    Evaluation.state == "failed",
                    Evaluation.verdict == Verdict.SYSTEM_ERROR,
                    # Dead-lettering exhausts this evaluation, not the submission.
                    Evaluation.failure_code.in_(RETRYABLE_FAILURES),
                    Evaluation.updated_at >= setting.updated_at,
                    Evaluation.updated_at <= now - SYSTEM_ERROR_DELAY,
                    ~exists().where(compensated.system_submission_id == Evaluation.submission_id),
                )
                .order_by(Evaluation.updated_at, Evaluation.id)
                .limit(BATCH_SIZE)
            )
        ).all()
        for submission_id, evaluation_id in rows:
            job = await _new_job(
                session,
                "auto_system_error",
                RejudgeFilters(submission_ids=(submission_id,), verdicts=(Verdict.SYSTEM_ERROR,)),
                system_submission_id=submission_id,
                total=1,
            )
            session.add(
                RejudgeTarget(
                    job_id=job.id,
                    submission_id=submission_id,
                    original_evaluation_id=evaluation_id,
                )
            )

    async def dispatch(self):
        async with self.sessions.begin() as session:
            await lock_rating_settlement(session, shared=True)
            await lock_admission(session)
            await self._complete(session)
            if self.admission is None:
                return
            now = await session.scalar(select(func.clock_timestamp()))
            await self._schedule_system_errors(session, now)
            counts = dict(
                (
                    await session.execute(
                        select(Evaluation.priority, func.count())
                        .where(Evaluation.state.in_(PENDING))
                        .group_by(Evaluation.priority)
                    )
                ).all()
            )
            urgent = counts.get(Priority.SELF_TEST, 0) + counts.get(Priority.CONTEST, 0)
            limit = min(BATCH_SIZE, (4 if urgent else 16) - counts.get(Priority.REJUDGE, 0))
            if limit <= 0:
                return
            targets = (
                select(RejudgeTarget, Submission, Evaluation)
                .options(
                    load_only(
                        Submission.id,
                        Submission.account_id,
                        Submission.language,
                        Submission.source_digest,
                        Submission.contest_key,
                        Submission.upsolving,
                        Submission.problem_version_id,
                    ),
                    load_only(Evaluation.id, Evaluation.problem_version_id),
                )
                .join(Submission, Submission.id == RejudgeTarget.submission_id)
                .join(Evaluation, _CURRENT)
                .where(_WAITING)
            )
            stale = Evaluation.id != RejudgeTarget.original_evaluation_id
            eligible = or_(
                Evaluation.state.in_(TERMINAL),
                and_(RejudgeJob.target_version_id.is_(None), stale),
            )
            job = await session.scalar(
                select(RejudgeJob)
                .where(
                    _DISPATCHABLE,
                    RejudgeJob.dispatch_after <= func.clock_timestamp(),
                    targets.with_only_columns(RejudgeTarget.job_id, maintain_column_froms=True)
                    .where(RejudgeTarget.job_id == RejudgeJob.id, eligible)
                    .correlate(RejudgeJob)
                    .exists(),
                )
                .order_by(RejudgeJob.dispatch_after, RejudgeJob.id)
                .limit(1)
            )
            if job is None:
                return
            job.dispatch_after = now + timedelta(seconds=1)
            rows = (
                await session.execute(
                    targets.where(
                        RejudgeTarget.job_id == job.id,
                        or_(
                            Evaluation.state.in_(TERMINAL),
                            and_(job.target_version_id is None, stale),
                        ),
                    )
                    .order_by(RejudgeTarget.submission_id)
                    .limit(limit)
                    .with_for_update(of=Evaluation)
                )
            ).all()
            for target, submission, current in rows:
                if await self._dispatch_target(session, job, target, submission, current):
                    target.skipped = True
                    job.skipped_count += 1
            _advance(job)

    async def _dispatch_target(self, session, job, target, submission, current):
        if job.target_version_id is None:
            if current.id != target.original_evaluation_id:
                return True
        else:
            target_revision = await rejudge_version_revision(session, job.target_version_id)
            current_revision = await rejudge_version_revision(session, current.problem_version_id)
            if current_revision >= target_revision:
                return True
        try:
            await self._enqueue(session, job, target, submission, current, uuid4())
        except SubmissionBusy:
            return False
        except (AdmissionUnavailable, ArtifactError, ValueError):
            # An immutable input or the active admission policy cannot admit this evaluation.
            return True
        return False
