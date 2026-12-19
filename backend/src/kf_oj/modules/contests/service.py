import json
from contextlib import nullcontext
from datetime import UTC, datetime
from hashlib import sha256

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import async_sessionmaker

from kf_oj.contracts.contests import (
    RATED_CAPACITY,
    ContestRating,
    ContestRatingSummary,
    ContestSettlement,
    RatingEntry,
    SettleContest,
    Standing,
)
from kf_oj.contracts.teams import TeamRankingPage
from kf_oj.infra.redis import RedisServices
from kf_oj.modules.contests.models import (
    ContestEntrant,
    ContestRatingChange,
    RatedContest,
    ScheduledContest,
    TeamRatingChange,
)
from kf_oj.modules.contests.public import freeze_at, lock_rating_settlement, profile_rating
from kf_oj.modules.contests.rating import INITIAL_RATING, PROMOTIONS, rating_deltas
from kf_oj.modules.contests.standings import Board
from kf_oj.modules.identity.public import (
    ContestAdministrationPort,
    Principal,
    submission_account_names,
)
from kf_oj.modules.submissions.public import contest_settlement_blocker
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
        if self.redis is None:
            async with self.sessions() as db:
                return await team_rankings(db, search, offset, limit)
        return await self.redis.public_value(
            self.sessions,
            "site:teams",
            TeamRankingPage,
            lambda db: team_rankings(db, search, offset, limit),
            ttl=30,
            variant=json.dumps((search, offset, limit)),
        )

    async def changes(self, principal: Principal, key: str, *, all_entries: bool):
        async with self.sessions.begin() as db:
            if all_entries:
                await self.authority.require_administrator(db, principal)
            contest = await db.get(RatedContest, key)
            if contest is None:
                return None
            individuals = select(ContestRatingChange).where(ContestRatingChange.contest_key == key)
            teams = select(TeamRatingChange).where(TeamRatingChange.contest_key == key)
            if not all_entries:
                schedule = await db.get(ScheduledContest, key)
                if schedule is not None and freeze_at(schedule) is not None:
                    return ContestRatingSummary(
                        settlement=settlement(contest), individuals=(), teams=()
                    )
                individuals = individuals.where(
                    ContestRatingChange.account_id == principal.account_id
                )
                teams = teams.where(
                    TeamRatingChange.team_id.in_(
                        select(ContestEntrant.team_id).where(
                            ContestEntrant.contest_key == key,
                            ContestEntrant.account_id == principal.account_id,
                        )
                    )
                )
            people = (
                await db.scalars(
                    individuals.order_by(ContestRatingChange.rank, ContestRatingChange.account_id)
                )
            ).all()
            names = (
                await submission_account_names(db, {row.account_id for row in people})
                if people
                else {}
            )
            profiles = team_profiles()
            groups = await db.execute(
                teams.add_columns(profiles.c.name)
                .join(profiles, profiles.c.id == TeamRatingChange.team_id)
                .order_by(TeamRatingChange.rank, profiles.c.name)
            )

            def entry(row, name):
                return RatingEntry(
                    name=name, rank=row.rank, old_rating=row.old_rating, new_rating=row.new_rating
                )

            return ContestRatingSummary(
                settlement=settlement(contest),
                individuals=tuple(entry(row, names[row.account_id]) for row in people),
                teams=tuple(entry(row, name) for row, name in groups),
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
            await lock_rating_settlement(db)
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
                if blocker := await contest_settlement_blocker(db, body.key):
                    raise SettlementConflict(blocker)
                board = await Board.load(db, scheduled, now, settlement=True)
                if board.teams is not None:
                    return await self._settle_teams(db, principal, board, now)
                entrants = {account for account, _ in board.cells}
                if board.pending:
                    raise SettlementConflict("official evaluations are pending")
                projected = {account: board.row(account) for account in entrants}
                rows = tuple(Board.rank(projected))
                if not 2 <= len(rows) <= RATED_CAPACITY:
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
        if not 2 <= len(rows) <= RATED_CAPACITY:
            raise ValueError("rating requires 2 to 512 official teams")
        if board.pending:
            raise SettlementConflict("official evaluations are pending")
        await self._require_settlement_order(db, board.contest.ends_at)
        accounts = [(row.account_id, row.rank) for row in board.individual.snapshot().rows]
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
        async with self.sessions() as db:
            return await profile_rating(db, principal.account_id, is_owner=True)
