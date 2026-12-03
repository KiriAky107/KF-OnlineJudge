"""Server-time eligibility for accounts that confirmed contest participation."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_oj.contracts.contests import ContestAgentAccess
from kf_oj.modules.contests.models import ContestEditorProblem, ContestEntrant, ScheduledContest


class AgentUnavailableDuringContest(RuntimeError):
    pass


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
