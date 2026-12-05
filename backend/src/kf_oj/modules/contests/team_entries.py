"""Contest roster snapshots and public team ranking projections."""

from collections import defaultdict
from uuid import UUID

from sqlalchemy import func, select

from kf_oj.contracts.contests import ContestTeam
from kf_oj.contracts.identity import PublicProfile
from kf_oj.contracts.teams import RankedTeam, RankedTeamMember, TeamRankingPage
from kf_oj.modules.identity.public import contest_account_profiles
from kf_oj.modules.teams.public import team_member_accounts, team_profiles

from .models import ContestEntrant, ContestTeamRegistration, TeamRatingChange
from .public import latest_public_ratings


async def contest_teams(db, key: str, *, team_id: UUID | None = None) -> dict[UUID, ContestTeam]:
    accounts = contest_account_profiles()
    teams = team_profiles()
    query = (
        select(
            teams.c.id, teams.c.name, accounts.c.username, accounts.c.nickname, accounts.c.avatar_id
        )
        .select_from(ContestTeamRegistration)
        .join(teams, teams.c.id == ContestTeamRegistration.team_id)
        .join(
            ContestEntrant,
            (ContestEntrant.contest_key == ContestTeamRegistration.contest_key)
            & (ContestEntrant.team_id == ContestTeamRegistration.team_id),
        )
        .join(accounts, accounts.c.id == ContestEntrant.account_id)
        .where(ContestTeamRegistration.contest_key == key)
        .order_by(
            (ContestEntrant.account_id == ContestTeamRegistration.registered_by_account_id).desc(),
            accounts.c.username,
        )
    )
    if team_id is not None:
        query = query.where(teams.c.id == team_id)
    names = {}
    members = defaultdict(list)
    for row in await db.execute(query):
        names[row.id] = row.name
        members[row.id].append(
            PublicProfile(username=row.username, nickname=row.nickname, avatar_id=row.avatar_id)
        )
    return {
        tid: ContestTeam(id=tid, name=name, members=tuple(members[tid]))
        for tid, name in names.items()
    }


async def team_rankings(db, search: str, offset: int, limit: int) -> TeamRankingPage:
    teams = team_profiles()
    stats = (
        select(
            TeamRatingChange.team_id,
            func.count().label("contests"),
            func.sum(TeamRatingChange.solved).label("solved"),
        )
        .group_by(TeamRatingChange.team_id)
        .subquery()
    )
    ranked = (
        select(
            teams,
            stats.c.contests,
            stats.c.solved,
            func.rank().over(order_by=teams.c.team_rating.desc()).label("rank"),
        )
        .join(stats, stats.c.team_id == teams.c.id)
        .subquery()
    )
    query = select(ranked).order_by(ranked.c.rank, ranked.c.name, ranked.c.id)
    if search:
        query = query.where(ranked.c.name.icontains(search, autoescape=True))
    rows = (await db.execute(query.offset(offset).limit(limit + 1))).mappings().all()
    page = rows[:limit]
    members = defaultdict(list)
    if page:
        roster = team_member_accounts([row.id for row in page]).subquery()
        accounts = contest_account_profiles()
        ratings = latest_public_ratings()
        member_query = (
            select(
                roster.c.team_id,
                accounts.c.username,
                accounts.c.nickname,
                accounts.c.avatar_id,
                ratings.c.rating,
            )
            .select_from(roster)
            .join(accounts, accounts.c.id == roster.c.account_id)
            .outerjoin(ratings, ratings.c.account_id == roster.c.account_id)
            .order_by((roster.c.role == "captain").desc(), accounts.c.username)
        )
        for member in await db.execute(member_query):
            members[member.team_id].append(
                RankedTeamMember(
                    username=member.username,
                    nickname=member.nickname,
                    avatar_id=member.avatar_id,
                    cf_rating=member.rating,
                )
            )
    return TeamRankingPage(
        items=tuple(RankedTeam(**row, members=tuple(members[row.id])) for row in page),
        next_offset=offset + limit if len(rows) > limit else None,
    )
