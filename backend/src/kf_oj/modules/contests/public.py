"""Server-time eligibility for accounts that confirmed contest participation."""

from datetime import UTC, datetime, timedelta
from ipaddress import ip_address, ip_network
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_oj.contracts.contests import ContestAgentAccess, ContestRating, RatingChange
from kf_oj.modules.contests.models import (
    ContestEditorProblem,
    ContestEntrant,
    ContestRatingChange,
    ContestTeamRegistration,
    RatedContest,
    ScheduledContest,
)
from kf_oj.modules.identity.public import Principal
from kf_oj.modules.problems.public import contest_only_version


class AgentUnavailableDuringContest(RuntimeError):
    pass


class ContestAccessDenied(PermissionError):
    pass


async def lock_rating_settlement(db: AsyncSession, *, shared: bool = False) -> None:
    """Rejudge writers take the shared side before admission, settlements take it exclusively."""
    lock = func.pg_advisory_xact_lock_shared if shared else func.pg_advisory_xact_lock
    await db.execute(select(lock(0x4B465243)))


def contest_is_settled(key):
    return select(RatedContest.key).where(RatedContest.key == key).exists()


def freeze_at(contest: ScheduledContest) -> datetime | None:
    if contest.freeze_minutes == 0 or contest.unfrozen_at is not None:
        return None
    duration = min(timedelta(minutes=contest.freeze_minutes), contest.ends_at - contest.starts_at)
    return contest.ends_at - duration


def require_contest_ip(
    contest: ScheduledContest, principal: Principal | None, client_ip: str | None, now: datetime
) -> None:
    if (
        not contest.allowed_ip_cidrs
        or not contest.starts_at <= now < contest.ends_at
        or (principal is not None and principal.is_administrator)
    ):
        return
    try:
        address = ip_address(client_ip)
    except ValueError:
        raise ContestAccessDenied("contest_ip_not_allowed") from None
    mapped = getattr(address, "ipv4_mapped", None)
    networks = (ip_network(entry, strict=False) for entry in contest.allowed_ip_cidrs)
    if not any(
        address in network or (mapped is not None and mapped in network) for network in networks
    ):
        raise ContestAccessDenied("contest_ip_not_allowed")


async def is_entrant(db: AsyncSession, principal: Principal, key: str) -> bool:
    return await db.get(ContestEntrant, (principal.account_id, key)) is not None


async def team_membership_locked(db: AsyncSession, team_id: UUID) -> bool:
    """Read after acquiring the team membership lock in the team domain."""
    now = func.clock_timestamp()
    running = (
        select(ContestTeamRegistration.team_id)
        .join(ScheduledContest, ScheduledContest.key == ContestTeamRegistration.contest_key)
        .where(
            ContestTeamRegistration.team_id == team_id,
            ScheduledContest.starts_at <= now,
            ScheduledContest.ends_at > now,
        )
    )
    return bool(await db.scalar(select(running.exists())))


def _registered_contests(account_id: UUID, *, discussion: bool = False):
    query = (
        select(ScheduledContest.key)
        .join(ContestEntrant, ContestEntrant.contest_key == ScheduledContest.key)
        .where(ContestEntrant.account_id == account_id)
    )
    if discussion:
        query = query.where(ScheduledContest.discussion_disabled)
    return query


def contest_problem_access(account_id, version_id):
    return (
        _registered_contests(account_id)
        .join(ContestEditorProblem, ContestEditorProblem.contest_key == ScheduledContest.key)
        .where(
            ContestEditorProblem.version_id == version_id,
            ScheduledContest.starts_at <= func.now(),
            or_(ScheduledContest.ends_at > func.now(), ScheduledContest.allow_upsolving),
        )
        .exists()
    )


async def has_active_participation(db: AsyncSession, account_id: UUID, *, discussion=False) -> bool:
    now = datetime.now(UTC)
    active = _registered_contests(account_id, discussion=discussion).where(
        ScheduledContest.starts_at <= now,
        ScheduledContest.ends_at > now,
    )
    return bool(await db.scalar(select(active.exists())))


async def require_agent_access(db: AsyncSession, account_id: UUID) -> None:
    if await has_active_participation(db, account_id):
        raise AgentUnavailableDuringContest


async def blocks_semantic_completion(db: AsyncSession, account_id: UUID, version_id: UUID) -> bool:
    now = datetime.now(UTC)
    restricted = (
        _registered_contests(account_id)
        .join(ContestEditorProblem, ContestEditorProblem.contest_key == ScheduledContest.key)
        .where(
            ContestEditorProblem.version_id == version_id,
            ScheduledContest.semantic_completion_enabled.is_(False),
            ScheduledContest.starts_at <= now,
            ScheduledContest.ends_at > now,
        )
    )
    return bool(await db.scalar(select(restricted.exists())))


async def agent_access(
    db: AsyncSession, account_id: UUID, *, discussion=False
) -> ContestAgentAccess:
    now = datetime.now(UTC)
    end, start = (
        await db.execute(
            _registered_contests(account_id, discussion=discussion)
            .with_only_columns(
                func.max(ScheduledContest.ends_at).filter(ScheduledContest.starts_at <= now),
                func.min(ScheduledContest.starts_at).filter(ScheduledContest.starts_at > now),
                maintain_column_froms=True,
            )
            .where(ScheduledContest.ends_at > now)
        )
    ).one()
    return ContestAgentAccess(blocked_until=end, next_start_at=start, checked_at=now)


async def profile_rating(db: AsyncSession, account_id: UUID, *, is_owner: bool) -> ContestRating:
    total = func.count().over()
    peak = func.max(ContestRatingChange.new_rating).over()
    entries = (
        await db.execute(
            select(
                ContestRatingChange, RatedContest, total, peak, ScheduledContest.public_standings
            )
            .join(RatedContest, RatedContest.key == ContestRatingChange.contest_key)
            .outerjoin(ScheduledContest, ScheduledContest.key == RatedContest.key)
            .where(ContestRatingChange.account_id == account_id)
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
                scheduled=public_standings is not None,
                contest_key=contest.key,
                title=contest.title,
                ended_at=contest.ended_at,
                rank=change.rank,
                old_rating=change.old_rating,
                new_rating=change.new_rating,
            )
            for change, contest, _, _, public_standings in entries
            if is_owner or public_standings is not False
        ),
    )


def latest_public_ratings():
    """Latest settled display score per account, including negative scores."""
    from sqlalchemy.dialects.postgresql import distinct_on

    return (
        select(ContestRatingChange.account_id, ContestRatingChange.new_rating.label("rating"))
        .ext(distinct_on(ContestRatingChange.account_id))
        .order_by(ContestRatingChange.account_id, ContestRatingChange.round_number.desc())
        .subquery()
    )


async def submission_contest(
    db: AsyncSession,
    principal: Principal,
    version_id: UUID,
    key: str | None,
    client_ip: str | None,
    now: datetime,
) -> tuple[str | None, bool, UUID | None]:
    """Authorize a new submission and resolve its contest context."""
    query = (
        select(ScheduledContest)
        .join(ContestEditorProblem, ContestEditorProblem.contest_key == ScheduledContest.key)
        .where(ContestEditorProblem.version_id == version_id)
        .with_for_update(read=True, of=ScheduledContest)
    )
    if key is None:
        # Prefer a running registration. Ended registrations only authorize
        # contest-only versions, never ordinary practice on a public problem.
        matches = (
            await db.scalars(
                query.where(
                    ScheduledContest.key.in_(_registered_contests(principal.account_id)),
                    ScheduledContest.starts_at <= now,
                    or_(ScheduledContest.ends_at > now, contest_only_version(version_id)),
                )
                .order_by(ScheduledContest.ends_at.desc())
                .limit(2)
            )
        ).all()
        if not matches:
            return None, False, None
        contest = matches[0]
        if len(matches) > 1 and (contest.ends_at <= now or matches[1].ends_at > now):
            raise ContestAccessDenied("contest_context_required")
        key = contest.key
    else:
        contest = await db.scalar(query.where(ScheduledContest.key == key))
        if contest is None:
            raise ContestAccessDenied("contest_problem_unavailable")
    require_contest_ip(contest, principal, client_ip, now)
    if now < contest.starts_at:
        raise ContestAccessDenied("contest_has_not_started")
    upsolving = now >= contest.ends_at
    entrant = await db.get(ContestEntrant, (principal.account_id, key))
    if upsolving:
        if not contest.allow_upsolving:
            raise ContestAccessDenied("contest_upsolving_disabled")
    elif entrant is None:
        raise ContestAccessDenied("contest_registration_required")
    return key, upsolving, entrant.team_id if entrant else None


async def require_contest_retry_ip(db, key, principal, client_ip, now):
    if key is not None:
        contest = await db.get(ScheduledContest, key)
        require_contest_ip(contest, principal, client_ip, now)


def hidden_contest_result(contest, created_at, upsolving: bool, now: datetime) -> bool:
    if upsolving:
        return False
    cutoff = freeze_at(contest)
    return (contest.format == "oi" and now < contest.ends_at) or (
        cutoff is not None and now >= cutoff and created_at >= cutoff
    )


def hide_contest_result(key, created_at, upsolving, now: datetime):
    """SQL predicate for account-facing submission projections."""
    contest = ScheduledContest
    return (
        select(contest.key)
        .where(
            contest.key == key,
            ~upsolving,
            or_(
                and_(contest.format == "oi", contest.ends_at > now),
                and_(
                    contest.unfrozen_at.is_(None),
                    contest.freeze_minutes > 0,
                    created_at
                    >= func.greatest(
                        contest.starts_at,
                        contest.ends_at - func.make_interval(0, 0, 0, 0, 0, contest.freeze_minutes),
                    ),
                ),
            ),
        )
        .exists()
    )


async def next_oi_end(db: AsyncSession, now: datetime) -> datetime | None:
    """The next time the public practice ranking may gain newly visible results."""
    return await db.scalar(
        select(func.min(ScheduledContest.ends_at)).where(
            ScheduledContest.format == "oi", ScheduledContest.ends_at > now
        )
    )


async def contest_uses_oi_scoring(session, key: str | None) -> bool | None:
    if key is None:
        return None
    return await session.scalar(
        select(ScheduledContest.format == "oi").where(ScheduledContest.key == key)
    )


def uses_last_oi_score(key):
    return (
        select(ScheduledContest.key)
        .where(
            ScheduledContest.key == key,
            ScheduledContest.format == "oi",
            ScheduledContest.oi_scoring_mode == "last",
        )
        .exists()
    )
