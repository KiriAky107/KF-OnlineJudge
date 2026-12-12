"""Owned submission projections. Infrastructure attempts never count as student attempts."""

from sqlalchemy import (
    DateTime,
    String,
    Uuid,
    and_,
    case,
    cast,
    column,
    func,
    or_,
    select,
    true,
    tuple_,
    values,
)
from sqlalchemy.dialects.postgresql import distinct_on

from kf_oj.contracts.learning_model import (
    ChatSubmissionDetails,
    ReviewEvaluationCategory,
    ReviewEvaluationSummary,
)
from kf_oj.modules.contests.public import hide_contest_result
from kf_oj.modules.problems.public import learning_version_labels
from kf_oj.modules.submissions.models import Evaluation, SelfTestPublicComparison, Submission
from kf_oj.modules.submissions.public import (
    LearningHistory,
    LearningPractice,
    LearningProgress,
    LearningRecord,
    TrainingAcceptanceTotals,
)

ORDINARY = (
    "accepted",
    "wrong_answer",
    "presentation_error",
    "compilation_error",
    "runtime_error",
    "time_limit_exceeded",
    "memory_limit_exceeded",
    "output_limit_exceeded",
)
_TRAINING_GRADES = and_(
    Evaluation.state == "finished",
    Evaluation.verdict.in_(ORDINARY),
    Evaluation.failure_code.is_(None),
)

_REVIEW_CATEGORIES: dict[str, ReviewEvaluationCategory] = {
    "accepted": "accepted",
    "compilation_error": "compilation_error",
    "wrong_answer": "wrong_answer",
    "runtime_error": "runtime_error",
    "time_limit_exceeded": "resource_limit",
    "memory_limit_exceeded": "resource_limit",
    "output_limit_exceeded": "resource_limit",
}


def visible_contest_result(as_of):
    now = func.now() if as_of is None else as_of
    return ~hide_contest_result(
        Submission.contest_key, Submission.created_at, Submission.upsolving, now
    )


async def hidden_snapshot_submissions(
    session, principal, version_ids, evidence_ids, *, created_at, as_of
):
    if not version_ids and not evidence_ids:
        return {}
    rows = await session.execute(
        select(Submission.id, Submission.problem_version_id).where(
            Submission.account_id == principal.account_id,
            ~visible_contest_result(as_of),
            or_(
                Submission.id.in_(evidence_ids),
                and_(
                    Submission.problem_version_id.in_(version_ids),
                    Submission.created_at <= created_at,
                ),
            ),
        )
    )
    return {submission_id: version_id for submission_id, version_id in rows}


async def recent_versions(session, principal, *, since, as_of=None):
    query = select(Submission.problem_version_id, Submission.created_at).where(
        Submission.account_id == principal.account_id,
        Submission.created_at >= since,
        visible_contest_result(as_of),
    )
    if as_of is not None:
        query = query.where(Submission.created_at <= as_of)
    latest = (
        query.ext(distinct_on(Submission.problem_id))
        .order_by(Submission.problem_id, Submission.created_at.desc(), Submission.id.desc())
        .subquery()
    )
    return tuple(
        await session.scalars(
            select(latest.c.problem_version_id)
            .order_by(latest.c.created_at.desc(), latest.c.problem_version_id)
            .limit(8)
        )
    )


def owned(principal, *, as_of, initial=True):
    query = (
        select(
            Submission.id.label("submission_id"),
            Evaluation.id.label("evaluation_id"),
            Submission.problem_id,
            Submission.problem_version_id,
            Submission.created_at,
            Evaluation.updated_at,
            Evaluation.state,
            Evaluation.verdict,
            Evaluation.failure_code,
        )
        .join(Evaluation, Evaluation.submission_id == Submission.id)
        .where(Submission.account_id == principal.account_id, visible_contest_result(as_of))
    )
    # Learning histories count the original practice attempt once.
    if initial:
        query = query.where(Evaluation.rejudge_operation_id.is_(None))
    return query


def _record(row, *, as_of=None) -> LearningRecord:
    visible = as_of is None or row.updated_at <= as_of
    return LearningRecord(
        row.submission_id,
        row.evaluation_id,
        row.problem_id,
        row.problem_version_id,
        row.created_at,
        row.state if visible else "unobserved",
        row.verdict if visible and row.state in {"finished", "failed", "cancelled"} else None,
        row.failure_code if visible else None,
    )


async def records(
    session,
    principal,
    *,
    since,
    limit,
    as_of=None,
    problem_ids=(),
    submission_id=None,
    anchor_submission_id=None,
):
    if not 1 <= limit <= 500 or since.utcoffset() is None:
        raise ValueError("invalid learning history range")
    if as_of is not None and (as_of.utcoffset() is None or as_of < since):
        raise ValueError("invalid learning history cutoff")
    if submission_id is not None and anchor_submission_id is not None:
        raise ValueError("choose one submission scope")
    query = owned(principal, as_of=as_of).where(Submission.created_at >= since)
    if as_of is not None:
        query = query.where(Submission.created_at <= as_of)
        # Do not let an evaluation updated later displace an observed record in the page.
        if submission_id is None:
            observed = Evaluation.updated_at <= as_of
            if anchor_submission_id is not None:
                observed = or_(observed, Submission.id == anchor_submission_id)
            query = query.where(observed)
    if problem_ids:
        query = query.where(Submission.problem_id.in_(problem_ids))
    if submission_id is not None:
        query = query.where(Submission.id == submission_id)
    if anchor_submission_id is not None:
        selected = select(
            Submission.id, Submission.created_at, Submission.problem_version_id, Submission.language
        ).where(
            Submission.id == anchor_submission_id,
            Submission.account_id == principal.account_id,
            Submission.created_at >= since,
            visible_contest_result(as_of),
        )
        if as_of is not None:
            selected = selected.where(Submission.created_at <= as_of)
        anchor = selected.subquery()
        query = query.join_from(
            Submission,
            anchor,
            and_(
                Submission.problem_version_id == anchor.c.problem_version_id,
                Submission.language == anchor.c.language,
                tuple_(Submission.created_at, Submission.id)
                <= tuple_(anchor.c.created_at, anchor.c.id),
            ),
        )
    rows = list(
        await session.execute(
            query.order_by(Submission.created_at.desc(), Submission.id.desc()).limit(limit + 1)
        )
    )
    return LearningHistory(
        tuple(_record(row, as_of=as_of) for row in rows[:limit]),
        len(rows) > limit,
    )


async def accepted(session, principal, version_ids, *, as_of=None):
    if not version_ids:
        return set()
    q = (
        select(Submission.problem_version_id)
        .join(
            Evaluation,
            and_(
                Evaluation.submission_id == Submission.id, Evaluation.rejudge_operation_id.is_(None)
            ),
        )
        .where(
            Submission.account_id == principal.account_id,
            Submission.problem_version_id.in_(version_ids),
            Evaluation.state == "finished",
            Evaluation.verdict == "accepted",
            Evaluation.failure_code.is_(None),
            visible_contest_result(as_of),
        )
        .distinct()
    )
    if as_of is not None:
        q = q.where(Submission.created_at <= as_of, Evaluation.updated_at <= as_of)
    return set(await session.scalars(q))


async def review_evaluation_category(
    session, principal, *, submission_id, evaluation_id, problem_version_id, as_of
) -> ReviewEvaluationCategory | None:
    verdict = await session.scalar(
        owned(principal, as_of=as_of, initial=False)
        .with_only_columns(Evaluation.verdict, maintain_column_froms=True)
        .where(
            Submission.id == submission_id,
            Submission.problem_version_id == problem_version_id,
            Submission.created_at <= as_of,
            Evaluation.id == evaluation_id,
            Evaluation.updated_at <= as_of,
            Evaluation.state == "finished",
            Evaluation.failure_code.is_(None),
        )
    )
    return _REVIEW_CATEGORIES.get(verdict)


async def guided_submission_details(
    session, principal, *, submission_id, problem_version_id, as_of
) -> ChatSubmissionDetails | None:
    verdict = case(
        (
            and_(
                Evaluation.state == "finished",
                Evaluation.failure_code.is_(None),
                Evaluation.updated_at <= as_of,
            ),
            Evaluation.verdict,
        )
    )
    row = (
        await session.execute(
            owned(principal, as_of=as_of)
            .with_only_columns(Submission.language, verdict, maintain_column_froms=True)
            .where(
                Submission.id == submission_id,
                Submission.problem_version_id == problem_version_id,
                Submission.created_at <= as_of,
            )
        )
    ).one_or_none()
    if row is None:
        return None
    language, verdict = row
    return ChatSubmissionDetails(
        language=language,
        evaluation=ReviewEvaluationSummary(category=_REVIEW_CATEGORIES.get(verdict)),
    )


async def practice(session, principal, version_ids, *, as_of):
    if as_of.utcoffset() is None:
        raise ValueError("timezone required")
    if not version_ids:
        return {}
    query = (
        select(
            Submission.problem_version_id,
            func.max(Submission.created_at),
            func.max(Submission.created_at).filter(Evaluation.verdict == "accepted"),
            func.min(Submission.created_at).filter(Evaluation.verdict == "accepted"),
        )
        .join(
            Evaluation,
            and_(
                Evaluation.submission_id == Submission.id, Evaluation.rejudge_operation_id.is_(None)
            ),
        )
        .where(
            Submission.account_id == principal.account_id,
            Submission.problem_version_id.in_(version_ids),
            Submission.created_at <= as_of,
            Evaluation.updated_at <= as_of,
            Evaluation.state == "finished",
            Evaluation.verdict.in_(ORDINARY),
            Evaluation.failure_code.is_(None),
            visible_contest_result(as_of),
        )
        .group_by(Submission.problem_version_id)
    )
    return {
        version_id: LearningPractice(attempt, latest_pass, first_pass)
        for version_id, attempt, latest_pass, first_pass in await session.execute(query)
    }


async def progress(session, principal, version_ids, *, since, as_of=None):
    if since.utcoffset() is None or (as_of is not None and as_of.utcoffset() is None):
        raise ValueError("timezone required")
    if not version_ids:
        return {}
    rank = (
        func.row_number()
        .over(
            partition_by=Submission.problem_version_id,
            order_by=(
                case((Evaluation.verdict == "accepted", 0), else_=1),
                Submission.created_at.desc(),
                Submission.id.desc(),
            ),
        )
        .label("rank")
    )
    ranked = (
        select(Submission.id.label("sid"), rank)
        .join(
            Evaluation,
            and_(
                Evaluation.submission_id == Submission.id, Evaluation.rejudge_operation_id.is_(None)
            ),
        )
        .where(
            Submission.account_id == principal.account_id,
            Submission.problem_version_id.in_(version_ids),
            Submission.created_at >= since,
            _TRAINING_GRADES,
            visible_contest_result(as_of),
        )
    )
    if as_of is not None:
        ranked = ranked.where(Submission.created_at <= as_of, Evaluation.updated_at <= as_of)
    ranked = ranked.subquery()
    q = (
        owned(principal, as_of=as_of)
        .join(ranked, ranked.c.sid == Submission.id)
        .where(ranked.c.rank <= 10)
        .order_by(Submission.problem_version_id, ranked.c.rank)
    )
    evidence = {vid: [] for vid in version_ids}
    for row in await session.execute(q):
        evidence[row.problem_version_id].append(_record(row))
    return {
        vid: LearningProgress(
            "completed"
            if any(r.verdict == "accepted" for r in rows)
            else "attempted"
            if rows
            else "not_started",
            tuple(rows),
        )
        for vid, rows in evidence.items()
    }


async def training_item_activity(session, principal, items, *, as_of):
    if as_of.utcoffset() is None or any(since.utcoffset() is None for _, _, since in items):
        raise ValueError("timezone required")
    if not items:
        return {}
    scope = values(
        column("item_id", Uuid),
        column("version_id", Uuid),
        column("since", DateTime(timezone=True)),
        name="training_items",
    ).data(items)
    query = (
        select(scope.c.item_id, func.bool_or(Evaluation.verdict == "accepted"))
        .select_from(scope)
        .join(
            Submission,
            and_(
                Submission.account_id == principal.account_id,
                Submission.problem_version_id == scope.c.version_id,
                Submission.created_at >= scope.c.since,
                Submission.created_at <= as_of,
            ),
        )
        .join(
            Evaluation,
            and_(
                Evaluation.submission_id == Submission.id, Evaluation.rejudge_operation_id.is_(None)
            ),
        )
        .where(_TRAINING_GRADES, Evaluation.updated_at <= as_of, visible_contest_result(as_of))
        .group_by(scope.c.item_id)
    )
    return {item_id: accepted for item_id, accepted in await session.execute(query)}


async def team_verdict_totals(session, cohort, version_ids, *, as_of):
    if not version_ids:
        return {}
    representative = (
        select(Submission.problem_version_id.label("version_id"), Evaluation.verdict)
        .select_from(Submission)
        .join(cohort, cohort.c.account_id == Submission.account_id)
        .join(
            Evaluation,
            and_(
                Evaluation.submission_id == Submission.id, Evaluation.rejudge_operation_id.is_(None)
            ),
        )
        .where(
            Submission.problem_version_id.in_(version_ids),
            Submission.created_at.between(cohort.c.since, as_of),
            Evaluation.updated_at <= as_of,
            Evaluation.state == "finished",
            Evaluation.verdict.in_(ORDINARY),
            Evaluation.failure_code.is_(None),
            visible_contest_result(as_of),
        )
        .ext(distinct_on(Submission.problem_version_id, Submission.account_id))
        .order_by(
            Submission.problem_version_id,
            Submission.account_id,
            case((Evaluation.verdict == "accepted", 0), else_=1),
            Submission.created_at.desc(),
            Submission.id.desc(),
        )
        .subquery()
    )
    totals = select(representative.c.version_id, representative.c.verdict, func.count()).group_by(
        representative.c.version_id, representative.c.verdict
    )
    grouped = {}
    for version, verdict, count in await session.execute(totals):
        grouped.setdefault(version, {})[verdict] = count
    return grouped


async def prerequisite_evidence(session, owner_id, tags, *, as_of):
    versions = learning_version_labels()
    labels = func.jsonb_array_elements_text(versions.c.tags).column_valued(
        "tag", joins_implicitly=True
    )
    query = (
        select(
            labels,
            Submission.id.label("submission_id"),
            Evaluation.id.label("evaluation_id"),
            Submission.problem_id,
            Submission.problem_version_id,
            Submission.created_at.label("submitted_at"),
            versions.c.metadata_revision,
        )
        .select_from(Submission)
        .join(Evaluation, Evaluation.submission_id == Submission.id)
        .join(versions, versions.c.id == Submission.problem_version_id)
        .where(
            Submission.account_id == owner_id,
            Submission.created_at <= as_of,
            Evaluation.updated_at <= as_of,
            Evaluation.state == "finished",
            Evaluation.verdict == "accepted",
            Evaluation.failure_code.is_(None),
            versions.c.available.is_(True),
            labels.in_(tags),
            visible_contest_result(as_of),
        )
        .ext(distinct_on(labels))
        .order_by(labels, Submission.created_at.desc(), Submission.id.desc())
    )
    return await session.execute(query)


async def acceptance_totals(session, cohort) -> dict[str, TrainingAcceptanceTotals]:
    grade = (
        select(1)
        .select_from(Submission)
        .join(
            Evaluation,
            and_(
                Evaluation.submission_id == Submission.id, Evaluation.rejudge_operation_id.is_(None)
            ),
        )
        .where(
            Submission.account_id == cohort.c.account_id,
            Submission.problem_version_id == cohort.c.version_id,
            Evaluation.state == "finished",
            Evaluation.failure_code.is_(None),
            Evaluation.final_report_digest.is_not(None),
        )
        .correlate(cohort)
    )
    already_passed = grade.where(
        Submission.created_at < cohort.c.since,
        Evaluation.updated_at < cohort.c.since,
        Evaluation.verdict == "accepted",
    ).exists()
    during = (
        grade.where(
            Submission.created_at >= cohort.c.since,
            Submission.created_at < cohort.c.until,
            Evaluation.updated_at < cohort.c.until,
            Evaluation.verdict.in_(ORDINARY),
        )
        .with_only_columns(
            func.min(Submission.created_at).label("first_attempt"),
            func.bool_or(Evaluation.verdict == "accepted").label("accepted"),
        )
        .lateral()
    )
    hinted = cohort.c.first_hint_at < during.c.first_attempt
    rows = await session.execute(
        select(
            cohort.c.source,
            func.count(),
            func.count(during.c.first_attempt),
            func.count().filter(during.c.accepted),
            func.count().filter(hinted),
            func.count().filter(hinted, during.c.accepted),
        )
        .select_from(cohort.join(during, true()))
        .where(~already_passed)
        .group_by(cohort.c.source)
    )
    return {row.source: TrainingAcceptanceTotals(*row[1:]) for row in rows}


async def self_test_comparison_totals(session, start, end) -> dict[bool, tuple[int, int, int]]:
    report = Evaluation.final_report
    binding = report["binding"]
    output = report["self_test_output"]
    stdout = output["stdout"].astext
    cases = report["cases"]
    case_count = case(
        (func.jsonb_typeof(cases) == "array", func.jsonb_array_length(cases)), else_=0
    )
    comparable = and_(
        Evaluation.verdict == "accepted",
        Evaluation.failure_code.is_(None),
        binding["evaluation_id"].astext == cast(Evaluation.id, String),
        binding["attempt_id"].astext == cast(Evaluation.current_attempt_id, String),
        binding["fencing_version"].astext == cast(Evaluation.fencing_version, String),
        case_count == 1,
        cases[0]["case_id"].astext == cast(SelfTestPublicComparison.self_test_id, String),
        stdout.is_not(None),
        output["stdout_truncated"].astext == "false",
        func.strpos(stdout, "\ufffd") == 0,
    )
    mismatch = func.sha256(func.convert_to(stdout, "UTF8")) != func.decode(
        SelfTestPublicComparison.expected_digest, "hex"
    )
    linked = SelfTestPublicComparison.diagnostic_request_id.is_not(None)
    rows = await session.execute(
        select(
            linked,
            func.count(),
            func.count().filter(comparable),
            func.count().filter(comparable, mismatch),
        )
        .select_from(SelfTestPublicComparison)
        .join(Evaluation, Evaluation.self_test_id == SelfTestPublicComparison.self_test_id)
        .where(
            Evaluation.state == "finished",
            Evaluation.final_report_digest.is_not(None),
            report.is_not(None),
            Evaluation.updated_at >= start,
            Evaluation.updated_at < end,
        )
        .group_by(linked)
    )
    return {
        origin: (completed, compared, different) for origin, completed, compared, different in rows
    }
