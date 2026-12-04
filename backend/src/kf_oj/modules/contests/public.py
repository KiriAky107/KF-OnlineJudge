"""Server-time eligibility for accounts that confirmed contest participation."""

from datetime import UTC, datetime, timedelta
from ipaddress import ip_address, ip_network
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_oj.contracts.contests import ContestAgentAccess
from kf_oj.modules.contests.models import ContestEditorProblem, ContestEntrant, ScheduledContest
from kf_oj.modules.identity.public import Principal


class AgentUnavailableDuringContest(RuntimeError):
    pass


class ContestAccessDenied(PermissionError):
    pass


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


def _registered_contests(account_id: UUID):
    return (
        select(ScheduledContest.key)
        .join(ContestEntrant, ContestEntrant.contest_key == ScheduledContest.key)
        .where(ContestEntrant.account_id == account_id)
    )


def contest_problem_access(account_id, version_id):
    return (
        _registered_contests(account_id)
        .join(ContestEditorProblem, ContestEditorProblem.contest_key == ScheduledContest.key)
        .where(
            ContestEditorProblem.version_id == version_id, ScheduledContest.starts_at <= func.now()
        )
        .exists()
    )


async def has_active_participation(db: AsyncSession, account_id: UUID, *, discussion=False) -> bool:
    now = datetime.now(UTC)
    active = _registered_contests(account_id).where(
        ScheduledContest.discussion_disabled if discussion else ScheduledContest.agent_disabled,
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
            _registered_contests(account_id)
            .with_only_columns(
                func.max(ScheduledContest.ends_at).filter(ScheduledContest.starts_at <= now),
                func.min(ScheduledContest.starts_at).filter(ScheduledContest.starts_at > now),
                maintain_column_froms=True,
            )
            .where(
                ScheduledContest.ends_at > now,
                ScheduledContest.discussion_disabled
                if discussion
                else ScheduledContest.agent_disabled,
            )
        )
    ).one()
    return ContestAgentAccess(blocked_until=end, next_start_at=start, checked_at=now)


def latest_public_ratings():
    """Latest settled display score per account, including negative scores."""
    from sqlalchemy.dialects.postgresql import distinct_on

    from .models import ContestRatingChange as Change

    return (
        select(Change.account_id, Change.new_rating.label("rating"))
        .ext(distinct_on(Change.account_id))
        .order_by(Change.account_id, Change.round_number.desc())
        .subquery()
    )


async def submission_contest(
    db: AsyncSession,
    principal: Principal,
    version_id: UUID,
    key: str | None,
    client_ip: str | None,
    now: datetime,
) -> tuple[str | None, bool]:
    """Authorize a new submission and resolve its contest context."""
    query = (
        select(ScheduledContest)
        .join(ContestEditorProblem, ContestEditorProblem.contest_key == ScheduledContest.key)
        .where(ContestEditorProblem.version_id == version_id)
        .with_for_update(read=True, of=ScheduledContest)
    )
    if key is None:
        matches = (
            await db.scalars(
                query.where(
                    ScheduledContest.key.in_(_registered_contests(principal.account_id)),
                    ScheduledContest.starts_at <= now,
                    ScheduledContest.ends_at > now,
                ).limit(2)
            )
        ).all()
        for contest in matches:
            require_contest_ip(contest, principal, client_ip, now)
        if len(matches) > 1:
            raise ContestAccessDenied("contest_context_required")
        return (matches[0].key if matches else None), False

    contest = await db.scalar(query.where(ScheduledContest.key == key))
    if contest is None:
        raise ContestAccessDenied("contest_problem_unavailable")
    require_contest_ip(contest, principal, client_ip, now)
    if now < contest.starts_at:
        raise ContestAccessDenied("contest_has_not_started")
    if now >= contest.ends_at:
        if not contest.allow_upsolving:
            raise ContestAccessDenied("contest_upsolving_disabled")
    elif not await is_entrant(db, principal, key):
        raise ContestAccessDenied("contest_registration_required")
    return key, now >= contest.ends_at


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
