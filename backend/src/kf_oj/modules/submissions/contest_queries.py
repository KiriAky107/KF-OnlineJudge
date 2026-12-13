"""Read current evaluations for the contest domain."""

from uuid import UUID

from sqlalchemy import and_, case, func, null, select, tuple_

from kf_oj.contracts.contests import ContestCaseResult, ContestSubmission, ContestSubmissionPage
from kf_oj.contracts.judging import Verdict
from kf_oj.modules.identity.public import submission_account_names
from kf_oj.modules.problems.public import oi_scoring_versions
from kf_oj.modules.submissions.models import CaseResult, Evaluation, Submission
from kf_oj.modules.submissions.public import ContestAttempt, ContestProblemTotals
from kf_oj.modules.submissions.queries import (
    VERIFIED_RESULT,
    cursor_decode,
    cursor_encode,
    summary,
    verified_attempt,
    weighted_case_points,
)

PENDING = ("queued", "claimed", "compiling", "running", "cancelling")
INVALID = (Verdict.CANCELLED, Verdict.SYSTEM_ERROR)


def _current(key):
    return (
        select(Submission, Evaluation)
        .select_from(Submission)
        .join(Evaluation, and_(Evaluation.submission_id == Submission.id, Evaluation.is_current))
        .where(Submission.contest_key == key)
    )


def _scored_cases(query):
    scoring = oi_scoring_versions()
    points = func.coalesce(scoring.c.case_points[CaseResult.position + 1], 1)
    return (
        query.join(*verified_attempt())
        .outerjoin(scoring, scoring.c.id == Evaluation.problem_version_id)
        .outerjoin(
            CaseResult,
            and_(
                CaseResult.evaluation_id == Evaluation.id,
                CaseResult.attempt_id == Evaluation.current_attempt_id,
            ),
        )
        .where(VERIFIED_RESULT, Evaluation.verdict.not_in(INVALID)),
        weighted_case_points(points),
    )


async def attempts(session, key, starts_at, ends_at, *, scoring, account_id=None):
    query = _current(key).where(Submission.created_at >= starts_at)
    if account_id is None:
        query = query.where(Submission.created_at < ends_at, ~Submission.upsolving)
    else:
        query = query.where(Submission.account_id == account_id)
    ordered = query.order_by(Submission.created_at, Submission.id)
    if scoring:
        scored, points = _scored_cases(
            query.with_only_columns(Submission.id, maintain_column_froms=True)
        )
        scores = (
            scored.add_columns(func.sum(points).label("points")).group_by(Submission.id).subquery()
        )
        ordered = ordered.outerjoin(scores, scores.c.id == Submission.id)
        score = scores.c.points
    else:
        score = null()
    rows = await session.stream(
        ordered.execution_options(yield_per=512).with_only_columns(
            Submission.account_id,
            Evaluation.problem_version_id,
            Submission.created_at,
            case((VERIFIED_RESULT, Evaluation.verdict)),
            Evaluation.state.in_(PENDING),
            score,
            Submission.upsolving,
            Submission.team_id,
        )
    )
    async for row in rows:
        yield ContestAttempt(*row)


async def problem_totals(
    session, key, starts_at, ends_at, now, account_id, team_id, team_mode, cutoff, include_board
):
    """Aggregate official submissions separately from personal upsolving."""
    official = and_(~Submission.upsolving, Submission.created_at < ends_at)
    mine = Submission.account_id == account_id
    entrant = Submission.team_id if team_mode else Submission.account_id
    team = and_(official, Submission.team_id == team_id) if team_id else False
    visible = Submission.created_at < cutoff if cutoff else True
    accepted = and_(VERIFIED_RESULT, Evaluation.verdict == Verdict.ACCEPTED)
    passed = and_(official, accepted, visible)
    version = Evaluation.problem_version_id
    query = (
        _current(key)
        .where(
            Submission.created_at >= starts_at,
            Submission.created_at <= now,
            (mine | official) if include_board else mine,
        )
        .with_only_columns(
            version,
            func.count().filter(mine).label("attempted"),
            func.count().filter(mine, passed).label("solved"),
            func.count().filter(mine, Submission.upsolving, accepted).label("upsolved"),
            func.count().filter(official).label("attempts"),
            func.count(entrant.distinct()).filter(passed).label("passed"),
            func.count().filter(team).label("team_attempts"),
            func.count().filter(team, passed).label("team_solved"),
        )
        .group_by(version)
    )
    return {
        version_id: ContestProblemTotals(*counts)
        for version_id, *counts in await session.execute(query)
    }


async def page(session, key, principal, after, limit, *, scoring, hidden):
    query = _current(key)
    if not principal.is_administrator:
        query = query.where(Submission.account_id == principal.account_id)
    if after is not None:
        query = query.where(tuple_(Submission.created_at, Submission.id) < cursor_decode(after))
    rows = (
        await session.execute(
            query.order_by(Submission.created_at.desc(), Submission.id.desc()).limit(limit + 1)
        )
    ).all()
    visible = rows[:limit]
    names = (
        await submission_account_names(session, {s.account_id for s, _ in visible})
        if visible
        else {}
    )
    ids = [s.id for s, _ in visible if scoring and not hidden(s.created_at, s.upsolving)]
    cases_by_id: dict[UUID, list[ContestCaseResult]] = {}
    if ids:
        scored, points = _scored_cases(
            query.with_only_columns(Submission.id, CaseResult, maintain_column_froms=True)
        )
        for sid, result, points_earned in await session.execute(
            scored.add_columns(points).where(Submission.id.in_(ids)).order_by(CaseResult.position)
        ):
            cases = cases_by_id.setdefault(sid, [])
            if result is not None:
                cases.append(
                    ContestCaseResult(
                        position=result.position,
                        verdict=result.verdict,
                        cpu_time_us=result.cpu_time_us,
                        memory_peak_bytes=result.memory_peak_bytes,
                        checker_message=result.checker_message,
                        score_ratio=float(result.partial_score_ratio)
                        if result.partial_score_ratio is not None
                        else None,
                        points=points_earned,
                    )
                )

    items = []
    for submission, evaluation in visible:
        concealed = hidden(submission.created_at, submission.upsolving)
        item = summary(submission, evaluation, names[submission.account_id], hidden=concealed)
        cases = cases_by_id.get(submission.id)
        items.append(
            ContestSubmission(
                **item.model_dump(),
                score=sum(c.points for c in cases) if cases is not None else None,
                cases=tuple(cases) if cases is not None else None,
            )
        )
    return ContestSubmissionPage(
        items=tuple(items),
        next_after=cursor_encode(visible[-1][0]) if len(rows) > limit else None,
    )
