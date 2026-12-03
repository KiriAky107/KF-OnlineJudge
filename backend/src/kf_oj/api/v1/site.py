from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from kf_oj.api.admin_dependencies import maintenance_reader
from kf_oj.api.dependencies import current_principal
from kf_oj.api.v1.community import Community, Writer
from kf_oj.contracts.site import (
    AdminNoticePage,
    AdminOverview,
    AdminSlide,
    CarouselSlide,
    PracticeDay,
    RankingOrder,
    RankingPage,
    SaveNotice,
    SaveSlide,
    SiteNotice,
)
from kf_oj.modules.identity.public import AdministrationDenied, Principal
from kf_oj.modules.submissions.rankings import PracticeStatistics

router = APIRouter(tags=["site"])


def practice_statistics(request: Request) -> PracticeStatistics:
    statistics = getattr(request.app.state, "practice_statistics", None)
    if statistics is None:
        raise HTTPException(503, "practice statistics unavailable")
    return statistics


Statistics = Annotated[PracticeStatistics, Depends(practice_statistics)]


@router.get("/admin/overview")
async def admin_overview(
    statistics: Statistics, principal: Annotated[Principal, Depends(maintenance_reader)]
) -> AdminOverview:
    return await statistics.admin_overview()


@router.get("/rankings")
async def rankings(
    statistics: Statistics,
    order: RankingOrder = "solved",
    search: Annotated[str, Query(max_length=24, pattern=r"^[^\x00]*$")] = "",
    offset: Annotated[int, Query(ge=0, le=2147483647)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> RankingPage:
    """Rank enabled accounts by distinct solved problems or latest settled rating (unrated last).
    Count each original submission on a public version once. Only a verified current AC solves a
    problem. Username breaks ties. Literal username search and pagination preserve global ranks.
    """
    return await statistics.rankings(order, search.strip(), offset, limit)


@router.get("/submissions/weekly-activity")
async def weekly_activity(statistics: Statistics) -> tuple[PracticeDay, ...]:
    """Seven Shanghai calendar days of submissions by enabled accounts on public versions.
    Count original submissions on their creation day. Accepted requires a verified current AC.
    """
    return await statistics.week()


@router.get("/notices")
async def notices(
    community: Community, limit: Annotated[int, Query(ge=1, le=100)] = 3
) -> tuple[SiteNotice, ...]:
    """Visible site notices, newest creation first."""
    return await community.notices(limit)


@router.get(
    "/admin/notices",
    responses={
        401: {"description": "Session required"},
        403: {"description": "Super administrator required"},
    },
)
async def admin_notices(
    principal: Annotated[Principal, Depends(current_principal)],
    community: Community,
    offset: Annotated[int, Query(ge=0, le=2147483647)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> AdminNoticePage:
    """List published and hidden site notices, newest creation first."""
    try:
        return await community.admin_notices(principal, offset, limit)
    except AdministrationDenied:
        raise HTTPException(403, "site notice requires administrator access") from None


@router.put(
    "/admin/notices/{notice_id}",
    status_code=204,
    responses={
        401: {"description": "Session required"},
        403: {"description": "Administrator, trusted origin and session CSRF token required"},
    },
)
async def save_notice(
    notice_id: UUID, body: SaveNotice, principal: Writer, community: Community
) -> None:
    """Create or replace a site notice at a stable UUID. Visibility takes effect on commit."""
    try:
        await community.save_notice(principal, notice_id, body)
    except AdministrationDenied:
        raise HTTPException(403, "site notice requires administrator access") from None


@router.get("/carousel")
async def carousel(community: Community) -> tuple[CarouselSlide, ...]:
    """Visible home slides ordered by position, then UUID."""
    return await community.carousel()


@router.get(
    "/admin/carousel",
    responses={
        401: {"description": "Session required"},
        403: {"description": "Super administrator required"},
    },
)
async def admin_carousel(
    principal: Annotated[Principal, Depends(current_principal)], community: Community
) -> tuple[AdminSlide, ...]:
    try:
        return await community.admin_carousel(principal)
    except AdministrationDenied:
        raise HTTPException(403, "administrator required") from None


@router.put(
    "/admin/carousel/{slide_id}",
    status_code=204,
    responses={
        401: {"description": "Session required"},
        403: {"description": "Administrator, trusted origin and session CSRF token required"},
    },
)
async def save_slide(
    slide_id: UUID, body: SaveSlide, principal: Writer, community: Community
) -> None:
    """Create or replace a slide, including its position and visibility."""
    try:
        await community.save_slide(principal, slide_id, body)
    except AdministrationDenied:
        raise HTTPException(403, "administrator required") from None
