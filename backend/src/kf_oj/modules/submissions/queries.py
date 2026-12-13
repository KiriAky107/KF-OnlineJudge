import asyncio
import base64
import json
from collections import Counter
from datetime import UTC, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import Date, and_, case, cast, false, func, null, select, tuple_, union_all
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import async_sessionmaker

from kf_oj.contracts.judging import MAX_SOURCE_BYTES, ArtifactReference, Verdict
from kf_oj.contracts.judging_versions import decode_report
from kf_oj.contracts.learning_model import ChatSubmissionSummary
from kf_oj.contracts.profiles import ProfileAchievement, ProfileSolvedProblem, ProfileSubmission
from kf_oj.contracts.submission_evidence import (
    CodeSubmissionRef,
    SubmissionCodeEvidence,
    SubmissionSourceExcerpt,
)
from kf_oj.contracts.submissions import (
    CancellationAccepted,
    ProblemSubmissionStatus,
    PublicCaseResult,
    PublicJudgement,
    SolvedDifficultyCounts,
    SubmissionActivity,
    SubmissionActivityDay,
    SubmissionComparison,
    SubmissionDetail,
    SubmissionEvaluationPage,
    SubmissionEvaluationRevision,
    SubmissionListItem,
    SubmissionPage,
    SubmissionProblemVersion,
    SubmissionSource,
    SubmissionSummary,
)
from kf_oj.infra.artifacts.models import Artifact
from kf_oj.infra.artifacts.repository import ArtifactRepository
from kf_oj.infra.artifacts.store import ArtifactError
from kf_oj.modules.contests.public import hide_contest_result, uses_last_oi_score
from kf_oj.modules.identity.public import Principal, submission_account_names
from kf_oj.modules.problems.public import (
    learning_version_labels,
    oi_scoring_versions,
    submission_version_labels,
)
from kf_oj.modules.submissions.models import CaseResult, Evaluation, JudgeAttempt, Submission
from kf_oj.modules.submissions.public import (
    CancellationPort,
    CancelUnavailable,
    CatalogStatistics,
    SubmissionUnavailable,
)
from kf_oj.modules.submissions.source_evidence import (
    compare_owned_sources,
    compiler_evidence,
    source_excerpt,
)

VERIFIED_RESULT = and_(
    Evaluation.state == "finished",
    Evaluation.failure_code.is_(None),
    Evaluation.final_report_digest.is_not(None),
)
VERIFIED_ACCEPTANCE = and_(VERIFIED_RESULT, Evaluation.verdict == Verdict.ACCEPTED)


def verified_attempt():
    return JudgeAttempt, and_(
        JudgeAttempt.id == Evaluation.current_attempt_id,
        JudgeAttempt.cleanup_complete.is_(True),
        JudgeAttempt.report_digest == Evaluation.final_report_digest,
    )


def weighted_case_points(points):
    return points * func.coalesce(
        CaseResult.partial_score_ratio, case((CaseResult.verdict == Verdict.ACCEPTED, 1), else_=0)
    )


def oi_submission_scores():
    scoring = oi_scoring_versions()
    points = weighted_case_points(scoring.c.case_points[CaseResult.position + 1])
    return (
        select(
            Submission.account_id,
            Submission.problem_id,
            func.coalesce(func.sum(points), 0).label("points"),
            uses_last_oi_score(Submission.contest_key).label("uses_last"),
            func.row_number()
            .over(
                partition_by=(
                    Submission.account_id,
                    Submission.contest_key,
                    Evaluation.problem_version_id,
                ),
                order_by=(Submission.created_at.desc(), Submission.id.desc()),
            )
            .label("contest_order"),
        )
        .select_from(Submission)
        .join(Evaluation, and_(Evaluation.submission_id == Submission.id, Evaluation.is_current))
        .join(scoring, scoring.c.id == Evaluation.problem_version_id)
        .join(*verified_attempt())
        .outerjoin(
            CaseResult,
            and_(
                CaseResult.evaluation_id == Evaluation.id,
                CaseResult.attempt_id == JudgeAttempt.id,
            ),
        )
        .where(
            VERIFIED_RESULT,
            ~Submission.upsolving,
            ~hidden_result_at(datetime.now(UTC)),
            (Submission.contest_key.is_(None))
            | Evaluation.verdict.not_in(
                (Verdict.COMPILATION_ERROR, Verdict.SYSTEM_ERROR, Verdict.CANCELLED)
            ),
        )
        .group_by(Submission.id, Evaluation.id)
    )


def eligible_oi_scores(query):
    submissions = query.subquery()
    return (
        select(submissions.c.account_id, submissions.c.problem_id, submissions.c.points)
        .where(~submissions.c.uses_last | (submissions.c.contest_order == 1))
        .subquery()
    )


async def _oi_score(
    session, account_id: UUID, as_of: datetime, public_versions
) -> int | float | None:
    scores = oi_submission_scores().where(
        Submission.account_id == account_id,
        Submission.created_at <= as_of,
        Evaluation.updated_at <= as_of,
    )
    if public_versions is not None:
        scores = scores.join(public_versions, public_versions.c.id == Evaluation.problem_version_id)
    submissions = eligible_oi_scores(scores)
    best = (
        select(func.max(submissions.c.points).label("points"))
        .group_by(submissions.c.problem_id)
        .subquery()
    )
    total = await session.scalar(select(func.sum(best.c.points)))
    if total is None:
        return None
    return int(total) if total == int(total) else float(total)


async def version_counts(session, visible_versions):
    version = Evaluation.problem_version_id
    query = (
        select(version, func.count().filter(Evaluation.verdict == Verdict.ACCEPTED), func.count())
        .select_from(Evaluation)
        .join(Submission, Submission.id == Evaluation.submission_id)
        .where(
            version.in_(visible_versions),
            Evaluation.is_current,
            VERIFIED_RESULT,
            Evaluation.verdict.not_in((Verdict.CANCELLED, Verdict.SYSTEM_ERROR)),
            ~hidden_result_at(datetime.now(UTC)),
        )
        .group_by(version)
    )
    return {key: accepted / judged for key, accepted, judged in await session.execute(query)}


async def catalog_counts(session, problem_ids: tuple[UUID, ...]) -> dict[UUID, CatalogStatistics]:
    if not problem_ids:
        return {}
    verdicts = tuple(
        verdict for verdict in Verdict if verdict not in (Verdict.CANCELLED, Verdict.SYSTEM_ERROR)
    )
    trusted = and_(
        Evaluation.state == "finished",
        Evaluation.final_report_digest.is_not(None),
        ~hidden_result_at(datetime.now(UTC)),
    )
    query = (
        select(
            Submission.problem_id,
            func.count(),
            *(func.count().filter(trusted, Evaluation.verdict == verdict) for verdict in verdicts),
        )
        .select_from(Submission)
        .outerjoin(
            Evaluation, and_(Evaluation.submission_id == Submission.id, Evaluation.is_current)
        )
        .where(Submission.problem_id.in_(problem_ids))
        .group_by(Submission.problem_id)
    )
    return {
        problem_id: CatalogStatistics(total, dict(zip(verdicts, counts, strict=True)))
        for problem_id, total, *counts in await session.execute(query)
    }


def cursor_encode(submission: Submission) -> str:
    return (
        base64.urlsafe_b64encode(
            f"{submission.created_at.isoformat()}|{submission.id}".encode("ascii")
        )
        .decode("ascii")
        .rstrip("=")
    )


def cursor_decode(value: str) -> tuple[datetime, UUID]:
    try:
        if not 1 <= len(value) <= 128:
            raise ValueError
        date, identifier = (
            base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
            .decode("ascii")
            .split("|")
        )
        timestamp = datetime.fromisoformat(date)
        if timestamp.utcoffset() is None:
            raise ValueError
        return timestamp, UUID(identifier)
    except (ValueError, UnicodeError):
        raise ValueError("invalid history cursor") from None


def hidden_result_at(now: datetime):
    return hide_contest_result(
        Submission.contest_key, Submission.created_at, Submission.upsolving, now
    )


def hidden_for(principal: Principal):
    return false() if principal.is_administrator else hidden_result_at(datetime.now(UTC))


def catalog_progress(principal: Principal):
    """Same version and visibility rules as problem_status, grouped before pagination."""
    passed = func.count().filter(VERIFIED_ACCEPTANCE, ~hidden_for(principal))
    return (
        select(
            Evaluation.problem_version_id.label("version_id"),
            case((passed > 0, "solved"), else_="attempted").label("status"),
        )
        .join(Submission, Submission.id == Evaluation.submission_id)
        .where(Submission.account_id == principal.account_id, Evaluation.is_current)
        .group_by(Evaluation.problem_version_id)
        .subquery()
    )


def summary(
    submission: Submission, evaluation: Evaluation, submitter: str | None = None, *, hidden=False
) -> SubmissionSummary:
    terminal = evaluation.state in {"finished", "failed", "cancelled"}
    return SubmissionSummary(
        submitter=submitter,
        submission_id=submission.id,
        evaluation_id=evaluation.id,
        problem_version_id=evaluation.problem_version_id,
        submitted_problem_version_id=submission.problem_version_id,
        result_hidden=hidden,
        language=submission.language,
        state="queued" if hidden else evaluation.state,
        created_at=submission.created_at,
        contest_key=submission.contest_key,
        team_id=submission.team_id,
        upsolving=submission.upsolving,
        updated_at=submission.created_at if hidden else evaluation.updated_at,
        attempts=0 if hidden else evaluation.attempts_count,
        verdict=evaluation.verdict if terminal and not hidden else None,
        failure_code=None if hidden else evaluation.failure_code,
    )


async def profile_submissions(session, owner_id: UUID, *, is_owner: bool):
    labels = submission_version_labels(include_nonpublic=False)
    rows = await session.execute(
        select(
            Submission.id,
            Evaluation.problem_version_id,
            labels.c.slug.label("problem_slug"),
            labels.c.title.label("problem_title"),
            Evaluation.state,
            Evaluation.verdict,
            Submission.created_at,
        )
        .select_from(Submission)
        .join(Evaluation, Evaluation.submission_id == Submission.id)
        .join(labels, labels.c.id == Evaluation.problem_version_id, isouter=is_owner)
        .where(
            Submission.account_id == owner_id,
            Evaluation.is_current,
            ~hidden_result_at(datetime.now(UTC)),
        )
        .order_by(Submission.created_at.desc(), Submission.id.desc())
        .limit(10)
    )
    return tuple(ProfileSubmission.model_validate(row) for row in rows.mappings())


async def profile_recent_solved(session, owner_id: UUID) -> tuple[ProfileSolvedProblem, ...]:
    latest = (
        select(
            Submission.id, Evaluation.problem_version_id, Submission.language, Submission.created_at
        )
        .join(Evaluation, Evaluation.submission_id == Submission.id)
        .where(
            Submission.account_id == owner_id,
            Evaluation.is_current,
            VERIFIED_ACCEPTANCE,
            ~hidden_result_at(datetime.now(UTC)),
        )
        .ext(distinct_on(Evaluation.problem_version_id))
        .order_by(Evaluation.problem_version_id, Submission.created_at.desc(), Submission.id.desc())
        .subquery()
    )
    versions = learning_version_labels()
    rows = await session.execute(
        select(
            latest.c.problem_version_id,
            versions.c.title.label("problem_title"),
            func.coalesce(versions.c.available, False).label("available"),
            latest.c.language,
            latest.c.created_at,
        )
        .outerjoin(versions, versions.c.id == latest.c.problem_version_id)
        .order_by(latest.c.created_at.desc(), latest.c.id.desc())
        .limit(8)
    )
    return tuple(ProfileSolvedProblem.model_validate(row) for row in rows.mappings())


async def profile_achievements(session, owner_id: UUID, *, is_owner: bool):
    labels = submission_version_labels(include_nonpublic=False)
    acceptance = (
        select(Submission.id)
        .join(Evaluation, Evaluation.submission_id == Submission.id)
        .where(
            Submission.account_id == owner_id,
            Evaluation.is_current,
            VERIFIED_ACCEPTANCE,
            ~hidden_result_at(datetime.now(UTC)),
        )
    )
    if not is_owner:
        acceptance = acceptance.join(labels, labels.c.id == Evaluation.problem_version_id)
    if await session.scalar(select(acceptance.exists())):
        return (ProfileAchievement(kind="first_acceptance"),)
    return ()


class SubmissionQueries:
    def __init__(
        self,
        sessions: async_sessionmaker,
        artifacts: ArtifactRepository,
        cancellation: CancellationPort | None = None,
    ):
        self.sessions, self.artifacts = sessions, artifacts
        self.cancellation = cancellation

    def _evaluation(self, submission_id: UUID, evaluation_id: UUID | None = None):
        return (
            select(Submission, Evaluation)
            .join(Evaluation, Evaluation.submission_id == Submission.id)
            .where(
                Submission.id == submission_id,
                Evaluation.is_current if evaluation_id is None else Evaluation.id == evaluation_id,
            )
        )

    def owned(self, principal: Principal, submission_id: UUID):
        return self._evaluation(submission_id).where(Submission.account_id == principal.account_id)

    async def page(
        self,
        principal: Principal,
        after: str | None,
        limit: int,
        problem_version_id: UUID | None = None,
        language: str | None = None,
        *,
        problem_slug: str | None = None,
        contest_key: str | None = None,
        verdict: Verdict | None = None,
        submitted_from: datetime | None = None,
        submitted_before: datetime | None = None,
        upsolving: bool | None = None,
        include_problem_versions: bool = False,
        all_accounts: bool = False,
    ) -> SubmissionPage:
        if not 1 <= limit <= 100:
            raise ValueError("invalid history limit")
        if submitted_from and submitted_before and submitted_from >= submitted_before:
            raise ValueError("invalid history interval")
        hidden = hidden_for(principal)
        labels = submission_version_labels(include_nonpublic=principal.is_administrator)
        query = (
            select(
                Submission,
                Evaluation,
                hidden,
                labels.c.slug,
                labels.c.title,
                labels.c.available,
            )
            .join(Evaluation, Evaluation.submission_id == Submission.id)
            .outerjoin(labels, labels.c.id == Evaluation.problem_version_id)
            .where(Evaluation.is_current)
            .order_by(Submission.created_at.desc(), Submission.id.desc())
            .limit(limit + 1)
        )
        site_wide = all_accounts and principal.is_administrator
        if not site_wide:
            query = query.where(Submission.account_id == principal.account_id)
        if problem_version_id is not None:
            query = query.where(Evaluation.problem_version_id == problem_version_id)
        if contest_key is not None:
            query = query.where(Submission.contest_key == contest_key)
        if verdict:
            query = query.where(
                ~hidden,
                Evaluation.state.in_(("finished", "failed", "cancelled")),
                Evaluation.verdict == verdict,
            )
        if submitted_from:
            query = query.where(Submission.created_at >= submitted_from)
        if submitted_before:
            query = query.where(Submission.created_at < submitted_before)
        if upsolving is not None:
            query = query.where(
                Submission.contest_key.is_not(None), Submission.upsolving == upsolving
            )
        if problem_slug:
            query = query.where(labels.c.slug == problem_slug)
        if language is not None:
            query = query.where(Submission.language == language)
        if after is not None:
            query = query.where(tuple_(Submission.created_at, Submission.id) < cursor_decode(after))
        async with self.sessions() as session:
            rows = (await session.execute(query)).all()
            entries = rows[:limit]
            names = (
                await submission_account_names(
                    session, {row.Submission.account_id for row in entries}
                )
                if site_wide and entries
                else {}
            )
            problem_versions = {}
            if include_problem_versions and entries:
                versions = learning_version_labels()
                identifiers = {row.Evaluation.problem_version_id for row in entries}
                version_labels = await session.execute(
                    select(versions.c.id, versions.c.title, versions.c.available).where(
                        versions.c.id.in_(identifiers)
                    )
                )
                problem_versions = {
                    identifier: SubmissionProblemVersion(title=title, available=available)
                    for identifier, title, available in version_labels
                }
        return SubmissionPage(
            items=tuple(
                SubmissionListItem(
                    **summary(s, e, names.get(s.account_id), hidden=hidden).model_dump(),
                    problem_slug=slug,
                    problem_title=title,
                    problem_available=bool(available),
                )
                for s, e, hidden, slug, title, available in entries
            ),
            next_after=cursor_encode(rows[limit - 1][0]) if len(rows) > limit else None,
            problem_versions=problem_versions,
        )

    async def activity(
        self, principal: Principal, *, as_of: datetime | None = None
    ) -> SubmissionActivity:
        async with self.sessions() as session:
            return await self.profile_activity(
                session, principal.account_id, is_owner=True, as_of=as_of
            )

    @staticmethod
    async def profile_activity(
        session, account_id: UUID, *, is_owner: bool, as_of: datetime | None = None
    ) -> SubmissionActivity:
        zone = ZoneInfo("Asia/Shanghai")
        now = as_of or datetime.now(UTC)
        end = now.astimezone(zone).date()
        start = end - timedelta(days=364)
        entries = (
            select(
                Submission.id,
                Submission.problem_id,
                Evaluation.problem_version_id,
                Submission.created_at,
            )
            .join(Evaluation, Evaluation.submission_id == Submission.id)
            .where(
                Evaluation.is_current,
                Submission.account_id == account_id,
                Submission.created_at >= datetime.combine(start, time.min, zone),
                Submission.created_at <= now,
                ~hidden_result_at(now),
            )
        )
        public_versions = None if is_owner else submission_version_labels(include_nonpublic=False)
        if public_versions is not None:
            entries = entries.join(
                public_versions, public_versions.c.id == Evaluation.problem_version_id
            )
        entries = entries.cte()
        day = cast(func.timezone(zone.key, entries.c.created_at), Date).label("day")
        days = select(day, null(), null(), func.count()).group_by(day)
        solved = (
            select(entries.c.problem_id, entries.c.problem_version_id)
            .join(Evaluation, Evaluation.submission_id == entries.c.id)
            .where(VERIFIED_ACCEPTANCE, Evaluation.updated_at <= now, Evaluation.is_current)
            .ext(distinct_on(entries.c.problem_id))
            .order_by(entries.c.problem_id, entries.c.created_at.desc(), entries.c.id.desc())
            .subquery()
        )
        versions = learning_version_labels()
        distribution = (
            select(
                cast(null(), Date), versions.c.difficulty, versions.c.difficulty_key, func.count()
            )
            .select_from(solved)
            .outerjoin(versions, versions.c.id == solved.c.problem_version_id)
            .group_by(versions.c.difficulty, versions.c.difficulty_key)
        )
        query = union_all(days, distribution).order_by("day")
        rows = (await session.execute(query)).all()
        oi_score = await _oi_score(session, account_id, now, public_versions)
        counts: Counter[str] = Counter()
        level_counts: Counter[str] = Counter()
        for day, tier, key, count in rows:
            if day is None:
                counts[tier or "unrated"] += count
                if key is not None:
                    level_counts[key] += count
        return SubmissionActivity(
            start=start,
            end=end,
            days=tuple(
                SubmissionActivityDay(day=day, count=count) for day, _, _, count in rows if day
            ),
            solved_by_difficulty=SolvedDifficultyCounts(**counts),
            solved_by_difficulty_key=level_counts,
            oi_score=oi_score,
        )

    async def detail(
        self, principal: Principal, submission_id: UUID, evaluation_id: UUID | None = None
    ) -> SubmissionDetail:
        query = self._evaluation(submission_id, evaluation_id)
        if not principal.is_administrator:
            query = query.where(Submission.account_id == principal.account_id)
        async with self.sessions() as session:
            row = (await session.execute(query.add_columns(hidden_for(principal)))).one_or_none()
            if row is None:
                raise SubmissionUnavailable("submission unavailable")
            owner = row[0].account_id
            owned = owner == principal.account_id
            submitter = (
                principal.username
                if owned
                else (await submission_account_names(session, {owner}))[owner]
            )
            return self._project_detail(row[0], row[1], hidden=row[2]).model_copy(
                update={"owned": owned, "submitter": submitter}
            )

    async def evaluation_history(
        self, principal: Principal, submission_id: UUID, after: UUID | None, limit: int
    ) -> SubmissionEvaluationPage:
        if not 1 <= limit <= 100:
            raise ValueError("invalid evaluation history limit")
        history = (
            select(Evaluation)
            .join(Submission, Evaluation.submission_id == Submission.id)
            .where(Submission.id == submission_id)
        )
        if not principal.is_administrator:
            history = history.where(Submission.account_id == principal.account_id)
        async with self.sessions() as session:
            if after is not None:
                cursor = await session.scalar(history.where(Evaluation.id == after))
                if cursor is None:
                    raise SubmissionUnavailable("submission evaluation unavailable")
                history = history.where(
                    tuple_(Evaluation.created_at, Evaluation.id) < (cursor.created_at, cursor.id)
                )
            evaluations = (
                await session.execute(
                    history.add_columns(hidden_for(principal))
                    .order_by(Evaluation.created_at.desc(), Evaluation.id.desc())
                    .limit(limit + 1)
                )
            ).all()
        if not evaluations and after is None:
            raise SubmissionUnavailable("submission evaluation unavailable")
        return SubmissionEvaluationPage(
            items=tuple(
                SubmissionEvaluationRevision(
                    evaluation_id=e.id,
                    problem_version_id=e.problem_version_id,
                    created_at=e.created_at,
                    state="queued" if hidden else e.state,
                    verdict=e.verdict
                    if not hidden and e.state in {"finished", "failed", "cancelled"}
                    else None,
                    is_current=e.is_current,
                )
                for e, hidden in evaluations[:limit]
            ),
            next_after=evaluations[limit - 1][0].id if len(evaluations) > limit else None,
        )

    async def problem_status(
        self, principal: Principal, version_id: UUID, *, contest_key: str | None = None
    ) -> ProblemSubmissionStatus:
        history = (
            select(Submission, Evaluation)
            .join(Evaluation, Evaluation.submission_id == Submission.id)
            .where(
                Submission.account_id == principal.account_id,
                Evaluation.problem_version_id == version_id,
                Evaluation.is_current,
            )
        )
        if contest_key is not None:
            history = history.where(Submission.contest_key == contest_key)
        solved = (
            history.with_only_columns(Submission.id)
            .where(VERIFIED_ACCEPTANCE, ~hidden_for(principal))
            .correlate(None)
            .exists()
        )
        latest = (
            history.add_columns(solved, hidden_for(principal))
            .order_by(Submission.created_at.desc(), Submission.id.desc())
            .limit(1)
        )
        async with self.sessions() as session:
            row = (await session.execute(latest)).one_or_none()
        if row is None:
            return ProblemSubmissionStatus(solved=False, latest=None)
        submission, evaluation, passed, hidden = row
        return ProblemSubmissionStatus(
            solved=passed, latest=summary(submission, evaluation, hidden=hidden)
        )

    @staticmethod
    def _project_detail(
        submission: Submission, evaluation: Evaluation, *, hidden=False
    ) -> SubmissionDetail:
        result = None
        if (
            not hidden
            and evaluation.state in {"finished", "failed", "cancelled"}
            and evaluation.final_report
        ):
            # A single joined snapshot, strict validation and explicit projection prevent leaking
            # internal bindings, artifacts, hidden case identifiers or partial attempt reports.
            report = decode_report(
                json.dumps(
                    evaluation.final_report, ensure_ascii=False, separators=(",", ":")
                ).encode()
            )
            if str(report.binding.evaluation_id) != str(evaluation.id):
                raise ValueError("stored result binding invalid")
            if report.verdict.value != evaluation.verdict:
                raise ValueError("stored result verdict invalid")
            result = PublicJudgement(
                compilation_status=report.compilation.status,
                diagnostics=report.compilation.diagnostics,
                diagnostics_truncated=report.compilation.diagnostics_truncated,
                cpu_time_us=report.run_cpu_time_us,
                memory_peak_bytes=report.run_memory_peak_bytes,
                cleanup_complete=report.cleanup_complete,
                cases=tuple(
                    PublicCaseResult(position=i, **c.model_dump(exclude={"case_id"}))
                    for i, c in enumerate(report.cases)
                ),
            )
        return SubmissionDetail(
            **summary(submission, evaluation, hidden=hidden).model_dump(), result=result
        )

    async def compare(
        self, principal: Principal, submission_id: UUID, other_id: UUID
    ) -> SubmissionComparison:
        if submission_id == other_id:
            raise SubmissionUnavailable("submission comparison unavailable")
        async with self.sessions() as session:
            left = (
                await session.execute(
                    self.owned(principal, submission_id).add_columns(hidden_for(principal))
                )
            ).one_or_none()
            right = (
                await session.execute(
                    self.owned(principal, other_id).add_columns(hidden_for(principal))
                )
            ).one_or_none()
            if left is None or right is None or left[0].problem_id != right[0].problem_id:
                raise SubmissionUnavailable("submission comparison unavailable")
            return SubmissionComparison(
                left=self._project_detail(left[0], left[1], hidden=left[2]),
                right=self._project_detail(right[0], right[1], hidden=right[2]),
                left_source=(await self._read_source(session, left[0])).decode("utf-8"),
                right_source=(await self._read_source(session, right[0])).decode("utf-8"),
                same_version=left[1].problem_version_id == right[1].problem_version_id,
            )

    async def cancel(self, principal: Principal, submission_id: UUID) -> CancellationAccepted:
        async with self.sessions() as session:
            row = (await session.execute(self.owned(principal, submission_id))).one_or_none()
        if row is None:
            raise SubmissionUnavailable("submission unavailable")
        submission, evaluation = row
        if self.cancellation is None or not await self.cancellation.cancel(evaluation.id):
            raise CancelUnavailable("cancellation service unavailable")
        return CancellationAccepted(submission_id=submission.id, evaluation_id=evaluation.id)

    async def learning_code_evidence(
        self,
        session,
        principal: Principal,
        *,
        since: datetime,
        as_of: datetime,
        problem_ids: tuple[UUID, ...],
        submission_id: UUID | None,
        comparison: bool,
        collect_control_flow: bool = False,
    ) -> SubmissionCodeEvidence | None:
        history = (
            select(Submission, Evaluation)
            .join(Evaluation, Evaluation.submission_id == Submission.id)
            .where(
                Submission.account_id == principal.account_id,
                Submission.created_at.between(since, as_of),
                Evaluation.rejudge_operation_id.is_(None),
                ~hidden_result_at(as_of),
            )
            .order_by(Submission.created_at.desc(), Submission.id.desc())
        )
        if problem_ids:
            history = history.where(Submission.problem_id.in_(problem_ids))
        selected = history
        if submission_id is not None:
            selected = selected.where(Submission.id == submission_id)
        found = (await session.execute(selected.limit(1))).one_or_none()
        if found is None:
            if submission_id is not None:
                raise SubmissionUnavailable("submission unavailable")
            return None

        submission, evaluation = found
        ref = self._code_ref(submission, evaluation)
        try:
            lines = (await self._read_source(session, submission)).splitlines()
        except SubmissionUnavailable:
            return SubmissionCodeEvidence(
                source=ref,
                source_available=False,
                line_count=None,
                compiler_locations=(),
                diagnostics_truncated=False,
            )

        report = (
            self._project_detail(submission, evaluation).result
            if evaluation.updated_at <= as_of
            else None
        )
        diagnostics = compiler_evidence(
            submission.language,
            report.diagnostics if report else "",
            len(lines),
            report.diagnostics_truncated if report else False,
        )
        diff = None
        if comparison:
            before = (
                await session.execute(
                    history.where(
                        Submission.problem_version_id == submission.problem_version_id,
                        Submission.language == submission.language,
                        tuple_(Submission.created_at, Submission.id)
                        < (submission.created_at, submission.id),
                    ).limit(1)
                )
            ).one_or_none()
            if before is not None:
                earlier, earlier_evaluation = before
                try:
                    source = await self._read_source(session, earlier)
                except SubmissionUnavailable:
                    source = None
                if source is not None:
                    diff = await asyncio.to_thread(
                        compare_owned_sources,
                        self._code_ref(earlier, earlier_evaluation),
                        source.splitlines(),
                        lines,
                        collect_control_flow=collect_control_flow,
                    )
        return SubmissionCodeEvidence(
            source=ref,
            source_available=True,
            line_count=len(lines),
            compiler_locations=diagnostics.locations,
            diagnostics_truncated=diagnostics.truncated,
            comparison=diff,
            compiler_correction=diagnostics.correction
            if evaluation.verdict == "compilation_error"
            and report is not None
            and report.compilation_status == "compilation_error"
            else None,
        )

    async def chat_submission_summary(
        self,
        session,
        principal: Principal,
        *,
        as_of: datetime,
        problem_version_id: UUID | None,
        submission_id: UUID | None,
    ) -> ChatSubmissionSummary | None:
        query = (
            select(Submission, Evaluation)
            .join(Evaluation, Evaluation.submission_id == Submission.id)
            .where(
                Submission.account_id == principal.account_id,
                Submission.created_at <= as_of,
                Evaluation.is_current,
                ~hidden_result_at(as_of),
            )
            .order_by(Submission.created_at.desc(), Submission.id.desc())
            .limit(1)
        )
        if problem_version_id is not None:
            query = query.where(Evaluation.problem_version_id == problem_version_id)
        if submission_id is not None:
            query = query.where(Submission.id == submission_id)
        row = (await session.execute(query)).one_or_none()
        if row is None:
            return None
        submission, evaluation = row
        detail = self._project_detail(submission, evaluation)
        report = detail.result
        try:
            line_count = len((await self._read_source(session, submission)).splitlines())
        except SubmissionUnavailable:
            line_count = None
        diagnostics = (
            compiler_evidence(
                submission.language, report.diagnostics, line_count, report.diagnostics_truncated
            )
            if report and line_count
            else None
        )
        return ChatSubmissionSummary(
            submission_id=submission.id,
            problem_version_id=evaluation.problem_version_id,
            language=submission.language,
            state=detail.state,
            verdict=detail.verdict,
            source_lines=line_count,
            compilation_status=report.compilation_status if report else None,
            compiler_locations=diagnostics.locations if diagnostics else (),
            compiler_issue=diagnostics.correction.kind
            if diagnostics and diagnostics.correction
            else None,
            cpu_time_us=report.cpu_time_us if report else None,
            memory_peak_bytes=report.memory_peak_bytes if report else None,
        )

    @staticmethod
    def _code_ref(submission: Submission, evaluation: Evaluation) -> CodeSubmissionRef:
        return CodeSubmissionRef(
            submission_id=submission.id,
            evaluation_id=evaluation.id,
            problem_version_id=evaluation.problem_version_id,
            language=submission.language,
        )

    async def visible_source(self, principal: Principal, submission_id: UUID):
        query = select(Submission).where(Submission.id == submission_id)
        if not principal.is_administrator:
            query = query.where(Submission.account_id == principal.account_id)
        async with self.sessions() as session:
            submission = await session.scalar(query)
            if submission is None:
                raise SubmissionUnavailable("submission unavailable")
            return SubmissionSource(
                submission_id=submission_id,
                language=submission.language,
                source=(await self._read_source(session, submission)).decode("utf-8"),
            )

    async def owned_source(self, principal: Principal, submission_id: UUID) -> bytes:
        async with self.sessions() as session:
            submission = await session.scalar(
                select(Submission).where(
                    Submission.id == submission_id, Submission.account_id == principal.account_id
                )
            )
            if submission is None:
                raise SubmissionUnavailable("submission unavailable")
            return await self._read_source(session, submission)

    async def owned_source_excerpt(
        self, principal: Principal, submission_id: UUID, start_line: int, end_line: int
    ) -> SubmissionSourceExcerpt:
        async with self.sessions() as session:
            row = (await session.execute(self.owned(principal, submission_id))).one_or_none()
            if row is None:
                raise SubmissionUnavailable("submission unavailable")
            submission, evaluation = row
            data = await self._read_source(session, submission)
        return SubmissionSourceExcerpt(
            source=self._code_ref(submission, evaluation),
            start_line=start_line,
            end_line=end_line,
            text=source_excerpt(data, start_line, end_line),
        )

    async def _read_source(self, session, submission: Submission) -> bytes:
        metadata = await session.get(Artifact, submission.source_digest)
        if (
            metadata is None
            or metadata.state != "ready"
            or not 1 <= metadata.bytes <= MAX_SOURCE_BYTES
        ):
            raise SubmissionUnavailable("submission source unavailable")
        reference = ArtifactReference(digest=metadata.digest, bytes=metadata.bytes)
        try:
            return await self.artifacts.read(session, reference)
        except ArtifactError:
            raise SubmissionUnavailable("submission source unavailable") from None


def _review_submissions(principal: Principal):
    from kf_oj.modules.problems.public import learning_submission_title

    return (
        select(
            Submission.id.label("submission_id"),
            Evaluation.problem_version_id,
            learning_submission_title(Evaluation.problem_version_id).label("problem_title"),
            Submission.language,
            Submission.created_at,
            Evaluation.id.label("evaluation_id"),
            Evaluation.state,
            Evaluation.verdict,
            Evaluation.failure_code,
        )
        .join_from(Submission, Evaluation, Evaluation.submission_id == Submission.id)
        .where(
            Submission.account_id == principal.account_id,
            Evaluation.is_current,
            ~hidden_result_at(datetime.now(UTC)),
        )
    )


async def latest_owned_submissions(session, principal, problem_version_id, limit) -> list[dict]:
    query = (
        _review_submissions(principal)
        .order_by(Submission.created_at.desc(), Submission.id.desc())
        .limit(limit)
    )
    if problem_version_id is not None:
        query = query.where(Evaluation.problem_version_id == problem_version_id)
    query = query.add_columns(
        func.kf_learning_mcp_submission(principal.account_id, Evaluation.id, False).label(
            "measurements"
        )
    )
    return [
        {
            **_review_submission_view(row),
            "cpu_time_us": (row["measurements"] or {}).get("cpu_time_us"),
            "memory_peak_bytes": (row["measurements"] or {}).get("memory_peak_bytes"),
        }
        for row in (await session.execute(query)).mappings()
    ]


async def owned_submission_review(
    session, principal, submission_id, authorize, read_source
) -> dict:
    owner = (
        await session.execute(
            select(Submission.account_id, Evaluation.problem_version_id)
            .join(Evaluation, Evaluation.submission_id == Submission.id)
            .where(Submission.id == submission_id, Evaluation.is_current)
        )
    ).one_or_none()
    if owner is None:
        raise LookupError
    if owner.account_id != principal.account_id:
        raise PermissionError
    await authorize(owner.problem_version_id)
    query = (
        _review_submissions(principal)
        .where(
            Submission.id == submission_id,
            Evaluation.problem_version_id == owner.problem_version_id,
        )
        .add_columns(
            func.kf_learning_mcp_submission(principal.account_id, Evaluation.id, True).label(
                "detail"
            )
        )
    )
    row = (await session.execute(query)).mappings().one_or_none()
    if row is None:
        raise PermissionError
    result = {**_review_submission_view(row), **row["detail"]}
    reference = result.pop("source_ref", None)
    if reference is None or read_source is None:
        result["source_status"] = "unavailable"
    else:
        ref = ArtifactReference.model_validate(reference)
        try:
            result["source"] = (await read_source(ref)).decode("utf-8")
        except (ArtifactError, UnicodeError):
            result["source_status"] = "unavailable"
    return result


def _review_submission_view(row) -> dict:
    return {
        "submission_id": str(row["submission_id"]),
        "problem_version_id": str(row["problem_version_id"]),
        "problem_title": row["problem_title"],
        "language": row["language"],
        "created_at": row["created_at"].isoformat(),
        "state": row["state"],
        "verdict": row["verdict"],
        "failure_code": row["failure_code"],
    }
