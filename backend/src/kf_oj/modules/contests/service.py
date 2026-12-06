import json
from contextlib import nullcontext
from datetime import UTC, datetime
from hashlib import sha256

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import async_sessionmaker

from kf_oj.contracts.contests import (
    ContestRating,
    ContestSettlement,
    RatingChange,
    SettleContest,
    Standing,
)
from kf_oj.contracts.teams import TeamRankingPage
from kf_oj.infra.cache_revisions import cache_revision
from kf_oj.infra.redis import RedisServices
from kf_oj.modules.contests.models import (
    ContestRatingChange,
    RatedContest,
    ScheduledContest,
    TeamRatingChange,
)
from kf_oj.modules.contests.rating import INITIAL_RATING, PROMOTIONS, rating_deltas
from kf_oj.modules.contests.standings import IGNORED, Board
from kf_oj.modules.identity.public import (
    ContestAdministrationPort,
    Principal,
    submission_account_names,
)
from kf_oj.modules.teams.public import team_profiles, update_team_rating

from .team_entries import team_rankings


class SettlementConflict(ValueError):
    pass


def settlement(row: RatedContest) -> ContestSettlement:
    return ContestSettlement(
        key=row.key,
        title=row.title,
        ended_at=row.ended_at,
        settled_at=row.settled_at,
        participants=row.participants,
        teams=row.teams,
    )


class ContestRatings:
    def __init__(
        self,
        sessions: async_sessionmaker,
        authority: ContestAdministrationPort,
        *,
        redis: RedisServices | None = None,
    ):
        self.sessions = sessions
        self.authority = authority
        self.redis = redis

    async def team_rankings(self, search: str, offset: int, limit: int):
        async with self.sessions() as db:
            if self.redis is None:
                return await team_rankings(db, search, offset, limit)
            scope = "site:teams"
            return await self.redis.public_value(
                scope,
                await cache_revision(db, scope),
                TeamRankingPage,
                lambda: team_rankings(db, search, offset, limit),
                ttl=30,
                variant=json.dumps((search, offset, limit)),
            )

    async def settle(self, principal: Principal, body: SettleContest) -> ContestSettlement:
        lease = (
            self.redis.lease("rating:settle", milliseconds=60_000)
            if self.redis
            else nullcontext(True)
        )
        async with lease as acquired, self.sessions.begin() as db:
            await self.authority.require_administrator(db, principal)
            if not acquired:
                raise SettlementConflict("contest settlement in progress")
            # One settlement order across all API processes.
            await db.execute(select(func.pg_advisory_xact_lock(0x4B465243)))
            scheduled = await db.get(ScheduledContest, body.key, with_for_update=True)
            existing = await db.get(RatedContest, body.key)
            now = datetime.now(UTC)
            if scheduled is not None:
                if existing is not None:
                    return settlement(existing)
                if not scheduled.is_rated:
                    raise SettlementConflict("contest_not_rated")
                if scheduled.ends_at > now:
                    raise ValueError("contest has not ended")
                board = await Board.load(db, scheduled, now)
                if board.teams is not None:
                    return await self._settle_teams(db, principal, board, now)
                entrants = {account for account, _ in board.cells}
                if any(s.pending for submissions in board.cells.values() for s in submissions):
                    raise SettlementConflict("official evaluations are pending")
                projected = {account: board.row(account) for account in entrants}
                rows = tuple(Board.rank(projected))
                if not 2 <= len(rows) <= 512:
                    raise ValueError("rating requires 2 to 512 official contestants")
                normalized = SettleContest(
                    key=body.key,
                    title=scheduled.title,
                    ended_at=scheduled.ends_at,
                    standings=tuple(Standing(username=row.username, rank=row.rank) for row in rows),
                )
            else:
                if body.standings is None:
                    raise ValueError("imported contests require standings")
                normalized = body

            ordered = tuple(sorted(normalized.standings, key=lambda row: (row.rank, row.username)))
            normalized = normalized.model_copy(
                update={
                    "title": normalized.title.strip(),
                    "ended_at": normalized.ended_at.astimezone(UTC),
                    "standings": ordered,
                }
            )
            digest = sha256(normalized.model_dump_json().encode()).hexdigest()
            if existing is not None:
                if existing.payload_digest != digest:
                    raise SettlementConflict("contest already settled with different standings")
                return settlement(existing)
            if normalized.ended_at > now:
                raise ValueError("contest has not ended")
            await self._require_settlement_order(db, normalized.ended_at)
            usernames = tuple(row.username for row in ordered)
            ids = await self.authority.contest_account_ids(db, usernames)
            if len(ids) != len(usernames):
                raise ValueError("standings contain unknown usernames")
            contest = RatedContest(
                key=body.key,
                title=normalized.title,
                ended_at=normalized.ended_at,
                settled_at=now,
                settled_by=principal.account_id,
                payload_digest=digest,
                participants=len(ordered),
            )
            db.add(contest)
            await db.flush()
            await self._rate_accounts(
                db, body.key, [(ids[row.username], row.rank) for row in ordered]
            )
            return settlement(contest)

    @staticmethod
    async def _require_settlement_order(db, ended_at):
        latest = await db.scalar(select(func.max(RatedContest.ended_at)))
        if latest is not None and ended_at < latest:
            raise SettlementConflict("settle older contests before newer contests")

    async def _settle_teams(self, db, principal, board: Board, now):
        standings = board.snapshot()
        rows = standings.rows
        if not 2 <= len(rows) <= 512:
            raise ValueError("rating requires 2 to 512 official teams")
        if any(attempt.pending for attempt in board.attempts):
            raise SettlementConflict("official evaluations are pending")
        await self._require_settlement_order(db, board.contest.ends_at)
        valid = tuple(
            attempt
            for attempt in board.attempts
            if attempt.team_id in board.teams and attempt.verdict not in IGNORED
        )
        names = await submission_account_names(db, {attempt.account_id for attempt in valid})
        individual = Board.project(board.contest, board.versions, names, valid)
        accounts = [(row.account_id, row.rank) for row in individual.snapshot().rows]
        ids = [row.team.id for row in rows]
        teams = team_profiles()
        ratings = dict(
            (
                await db.execute(select(teams.c.id, teams.c.team_rating).where(teams.c.id.in_(ids)))
            ).all()
        )
        old_ratings = [ratings[tid] for tid in ids]
        deltas = rating_deltas(old_ratings, [row.rank for row in rows])
        contest = RatedContest(
            key=board.contest.key,
            title=board.contest.title,
            ended_at=board.contest.ends_at,
            settled_at=now,
            settled_by=principal.account_id,
            payload_digest=sha256(standings.model_dump_json().encode()).hexdigest(),
            participants=len(accounts),
            teams=len(rows),
        )
        db.add(contest)
        await db.flush()
        for row, tid, old, delta in zip(rows, ids, old_ratings, deltas, strict=True):
            new = old + delta
            await update_team_rating(db, tid, new)
            db.add(
                TeamRatingChange(
                    contest_key=contest.key,
                    team_id=tid,
                    rank=row.rank,
                    solved=row.solved,
                    old_rating=old,
                    new_rating=new,
                )
            )
        await self._rate_accounts(db, contest.key, accounts)
        return settlement(contest)

    @staticmethod
    async def _rate_accounts(db, key, accounts):
        if not accounts:
            return
        changes = await db.scalars(
            select(ContestRatingChange)
            .where(ContestRatingChange.account_id.in_([account for account, _ in accounts]))
            .ext(distinct_on(ContestRatingChange.account_id))
            .order_by(ContestRatingChange.account_id, ContestRatingChange.round_number.desc())
        )
        previous = {row.account_id: row for row in changes}
        ratings = [
            previous[account].internal_rating if account in previous else INITIAL_RATING
            for account, _ in accounts
        ]
        deltas = (
            rating_deltas(ratings, [rank for _, rank in accounts]) if len(accounts) > 1 else [0]
        )
        for (account, rank), rating, delta in zip(accounts, ratings, deltas, strict=True):
            prior = previous.get(account)
            rounds = prior.round_number if prior else 0
            internal = rating + delta
            remaining = sum(PROMOTIONS[rounds + 1 :])
            db.add(
                ContestRatingChange(
                    contest_key=key,
                    account_id=account,
                    rank=rank,
                    round_number=rounds + 1,
                    old_rating=prior.new_rating if prior else 0,
                    new_rating=internal - remaining,
                    internal_rating=internal,
                )
            )
        await db.flush()

    async def profile(self, principal: Principal) -> ContestRating:
        scope = ContestRatingChange.account_id == principal.account_id
        # A single statement keeps the counts and the recent rows on the same snapshot.
        total = func.count().over()
        peak = func.max(ContestRatingChange.new_rating).over()
        async with self.sessions() as db:
            entries = (
                await db.execute(
                    select(ContestRatingChange, RatedContest, total, peak)
                    .join(RatedContest, RatedContest.key == ContestRatingChange.contest_key)
                    .where(scope)
                    .order_by(ContestRatingChange.round_number.desc())
                    .limit(50)
                )
            ).all()
        return ContestRating(
            rating=entries[0][0].new_rating if entries else None,
            highest_rating=entries[0][3] if entries else None,
            rated_contests=entries[0][2] if entries else 0,
            history=tuple(
                RatingChange(
                    contest_key=contest.key,
                    title=contest.title,
                    ended_at=contest.ended_at,
                    rank=change.rank,
                    old_rating=change.old_rating,
                    new_rating=change.new_rating,
                )
                for change, contest, _, _ in entries
            ),
        )
