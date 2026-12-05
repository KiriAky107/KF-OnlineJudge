"""PostgreSQL-backed team membership and captain checks."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_oj.contracts.teams import TeamRole
from kf_oj.modules.identity.public import ActiveSessionPort, Principal, enabled_account_ids

from .models import Team, TeamMembership

MEMBER_ROLES = ("captain", "member")


class TeamUnavailable(LookupError):
    pass


class TeamPermissionDenied(ValueError):
    pass


class TeamConflict(ValueError):
    pass


class TeamMembershipLocked(TeamConflict):
    pass


async def lock_team_membership(session: AsyncSession, team_id: UUID) -> None:
    # Registration snapshots and approved membership writes share this lock.
    row = await session.scalar(
        select(Team.id).where(Team.id == team_id).with_for_update(key_share=True)
    )
    if row is None:
        raise TeamUnavailable("team unavailable")


def team_profiles():
    return select(Team.id, Team.name, Team.description, Team.team_rating).subquery()


def team_member_accounts(team_ids):
    return select(TeamMembership.team_id, TeamMembership.account_id, TeamMembership.role).where(
        TeamMembership.team_id.in_(team_ids), TeamMembership.role.in_(MEMBER_ROLES)
    )


async def captained_roster(
    session: AsyncSession, principal: Principal, team_id: UUID
) -> tuple[UUID, ...]:
    await lock_team_membership(session, team_id)
    members = (await session.execute(team_member_accounts((team_id,)))).all()
    if not any(row.account_id == principal.account_id and row.role == "captain" for row in members):
        raise TeamPermissionDenied("contest_team_captain_required")
    return tuple(row.account_id for row in members)


async def update_team_rating(session: AsyncSession, team_id: UUID, rating: int) -> None:
    from sqlalchemy import update

    await session.execute(update(Team).where(Team.id == team_id).values(team_rating=rating))


def active_team_learners(team_id: UUID):
    return select(TeamMembership.account_id, TeamMembership.approved_at).where(
        TeamMembership.team_id == team_id,
        TeamMembership.role == "member",
        TeamMembership.account_id.in_(enabled_account_ids()),
    )


async def require_team_role(
    session: AsyncSession,
    identity: ActiveSessionPort,
    principal: Principal,
    team_id: UUID,
    *,
    captain: bool = False,
) -> TeamRole:
    """Hold the original membership until the caller finishes its transaction."""
    await identity.require_active_session(session, principal)
    allowed = ("captain",) if captain else ("captain", "member")
    role = await session.scalar(
        select(TeamMembership.role)
        .where(
            TeamMembership.team_id == team_id,
            TeamMembership.account_id == principal.account_id,
            TeamMembership.role.in_(allowed),
        )
        .with_for_update(read=True)
    )
    if role is None:
        raise TeamPermissionDenied("team role required")
    return role
