import json
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import Date, and_, cast, func, null, select

from kf_oj.contracts.judging import Verdict
from kf_oj.contracts.site import AdminOverview, PracticeDay, RankingEntry, RankingOrder, RankingPage
from kf_oj.infra.cache_revisions import cache_revision
from kf_oj.infra.redis import RedisServices
from kf_oj.modules.contests.public import latest_public_ratings, next_oi_end
from kf_oj.modules.identity.public import account_count, enabled_account_ids, public_accounts
from kf_oj.modules.problems.public import public_problem_count, public_version_titles

from .models import Evaluation, Submission
from .queries import (
    VERIFIED_ACCEPTANCE,
    VERIFIED_RESULT,
    eligible_oi_scores,
    hidden_result_at,
    oi_submission_scores,
)


def _public_practice(*columns):
    versions = public_version_titles().subquery()
    return (
        select(*columns)
        .select_from(Submission)
        .join(versions, versions.c.id == Submission.problem_version_id)
        .outerjoin(
            Evaluation, and_(Evaluation.submission_id == Submission.id, Evaluation.is_current)
        )
    )


def _public_oi_totals():
    versions = public_version_titles().subquery()
    submissions = eligible_oi_scores(
        oi_submission_scores().join(versions, versions.c.id == Submission.problem_version_id)
    )
    best = (
        select(submissions.c.account_id, func.max(submissions.c.points).label("points"))
        .group_by(submissions.c.account_id, submissions.c.problem_id)
        .subquery()
    )
    return (
        select(best.c.account_id, func.sum(best.c.points).label("total"))
        .group_by(best.c.account_id)
        .subquery()
    )


class PracticeStatistics:
    def __init__(self, sessions, *, redis: RedisServices | None = None):
        self.sessions = sessions
        self.redis = redis

    async def rankings(
        self, order: RankingOrder, search: str, offset: int, limit: int
    ) -> RankingPage:
        async with self.sessions() as db:
            now = datetime.now(UTC)
            if self.redis is None:
                return await self._rankings(db, order, search, offset, limit, now)
            scope = "site:rankings"
            revision = await cache_revision(db, scope)
            end = await next_oi_end(db, now)
            return await self.redis.public_value(
                scope,
                revision,
                RankingPage,
                lambda: self._rankings(db, order, search, offset, limit, now),
                ttl=30,
                variant=json.dumps((order, search, offset, limit, str(end))),
            )

    async def _rankings(self, db, order, search, offset, limit, now):
        accounts = public_accounts()
        practice = (
            _public_practice(
                Submission.account_id,
                func.count().label("submissions"),
                func.count(Submission.problem_id.distinct())
                .filter(VERIFIED_ACCEPTANCE)
                .label("solved"),
            )
            .where(
                VERIFIED_RESULT,
                ~hidden_result_at(now),
                Evaluation.verdict.not_in((Verdict.CANCELLED, Verdict.SYSTEM_ERROR)),
            )
            .group_by(Submission.account_id)
            .subquery()
        )
        ratings = latest_public_ratings()
        solved = func.coalesce(practice.c.solved, 0)
        submissions = func.coalesce(practice.c.submissions, 0)
        standings = accounts.outerjoin(practice, practice.c.account_id == accounts.c.id).outerjoin(
            ratings, ratings.c.account_id == accounts.c.id
        )
        oi_score = null()
        if order == "oi":
            totals = _public_oi_totals()
            standings = standings.outerjoin(totals, totals.c.account_id == accounts.c.id)
            oi_score = func.coalesce(totals.c.total, 0)
        metric = {"oi": oi_score, "cf": ratings.c.rating, "rating": ratings.c.rating}.get(
            order, solved
        )
        rank = func.row_number().over(order_by=(metric.desc().nulls_last(), accounts.c.username))
        ranked = (
            select(
                rank.label("rank"),
                accounts.c.username,
                accounts.c.nickname,
                accounts.c.avatar_id,
                accounts.c.signature,
                solved.label("solved"),
                submissions.label("submissions"),
                func.coalesce(solved / func.nullif(submissions, 0), 0).label("acceptance_rate"),
                oi_score.label("oi_score"),
                ratings.c.rating,
            )
            .select_from(standings)
            .subquery()
        )
        query = select(ranked)
        if search:
            query = query.where(ranked.c.username.icontains(search, autoescape=True))
        rows = (
            (await db.execute(query.order_by(ranked.c.rank).offset(offset).limit(limit + 1)))
            .mappings()
            .all()
        )
        return RankingPage(
            items=tuple(RankingEntry(**row) for row in rows[:limit]),
            next_offset=offset + limit if len(rows) > limit else None,
        )

    async def admin_overview(self) -> AdminOverview:
        zone = ZoneInfo("Asia/Shanghai")
        start = datetime.combine(datetime.now(zone).date(), time.min, zone)
        query = (
            select(
                account_count(),
                public_problem_count(),
                func.count(Submission.id),
                func.count().filter(VERIFIED_ACCEPTANCE, ~hidden_result_at(datetime.now(UTC))),
            )
            .select_from(Submission)
            .outerjoin(
                Evaluation, and_(Evaluation.submission_id == Submission.id, Evaluation.is_current)
            )
            .where(
                Submission.created_at >= start, Submission.created_at < start + timedelta(days=1)
            )
        )
        async with self.sessions() as db:
            users, problems, submitted, accepted = (await db.execute(query)).one()
        return AdminOverview(
            users=users,
            public_problems=problems,
            today_submissions=submitted,
            today_accepted=accepted,
        )

    async def week(self) -> tuple[PracticeDay, ...]:
        zone = ZoneInfo("Asia/Shanghai")
        now = datetime.now(zone)
        start = now.date() - timedelta(days=6)
        day = cast(func.timezone(zone.key, Submission.created_at), Date)
        query = (
            _public_practice(
                day,
                func.count(),
                func.count().filter(VERIFIED_ACCEPTANCE, ~hidden_result_at(datetime.now(UTC))),
            )
            .where(
                Submission.account_id.in_(enabled_account_ids()),
                Submission.created_at.between(datetime.combine(start, time.min, zone), now),
            )
            .group_by(day)
        )
        async with self.sessions() as db:
            counts = {d: (total, ac) for d, total, ac in await db.execute(query)}
        result = []
        for i in range(7):
            date = start + timedelta(days=i)
            total, accepted = counts.get(date, (0, 0))
            result.append(PracticeDay(day=date, total=total, accepted=accepted))
        return tuple(result)
