from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from kf_oj.api.dependencies import optional_principal
from kf_oj.contracts.difficulty import DifficultyKey, DifficultyLevel
from kf_oj.contracts.problems import (
    CatalogOverview,
    ProblemDetail,
    ProblemDifficulty,
    ProblemPage,
    SolveStatus,
)
from kf_oj.modules.identity.public import Principal
from kf_oj.modules.problems.public import ProblemUnavailable
from kf_oj.modules.problems.service import ProblemService

router = APIRouter(prefix="/problems", tags=["problems"])


def service(request: Request) -> ProblemService:
    component = getattr(request.app.state, "problems", None)
    if component is None:
        raise HTTPException(503, "problem service unavailable")
    return component


@router.get("", response_model=ProblemPage)
async def list_problems(
    request: Request,
    response: Response,
    principal: Annotated[Principal | None, Depends(optional_principal)],
    solve_status: SolveStatus | None = None,
    after: Annotated[str | None, Query(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    search: Annotated[str | None, Query(min_length=1, max_length=80)] = None,
    difficulty: ProblemDifficulty | None = None,
    difficulty_key: DifficultyKey | None = None,
    tag: Annotated[str | None, Query(min_length=1, max_length=40)] = None,
) -> ProblemPage:
    response.headers["Cache-Control"] = "private, no-store"
    if solve_status and principal is None:
        raise HTTPException(401, "authentication required")
    return await service(request).list(
        principal=principal,
        solve_status=solve_status,
        after=after,
        limit=limit,
        search=search.strip() if search else None,
        difficulty=difficulty,
        difficulty_key=difficulty_key,
        tag=tag,
    )


@router.get("/difficulty-levels", response_model=tuple[DifficultyLevel, ...])
async def list_difficulty_levels(request: Request):
    return await service(request).levels()


@router.get("/random")
async def random_problem(request: Request, response: Response) -> UUID | None:
    """Pick one published active version from the public catalog, or null when empty."""
    response.headers["Cache-Control"] = "no-store"
    return await service(request).random_version()


def with_execution_availability(request: Request, detail: ProblemDetail) -> ProblemDetail:
    available = all(
        getattr(request.app.state, name, None) is not None for name in ("self_tests", "submissions")
    )
    return detail.model_copy(update={"execution_available": available})


@router.get(
    "/versions/{version_id}",
    response_model=ProblemDetail,
    responses={404: {"description": "Public problem version unavailable."}},
)
async def problem_version(
    version_id: UUID,
    request: Request,
    response: Response,
) -> ProblemDetail:
    response.headers["Cache-Control"] = "private, no-store"
    try:
        return with_execution_availability(request, await service(request).detail(version_id))
    except ProblemUnavailable:
        raise HTTPException(404, "problem version unavailable") from None


@router.get(
    "/slug/{slug}",
    response_model=ProblemDetail,
    responses={404: {"description": "Public problem unavailable."}},
)
async def problem_by_slug(
    slug: str,
    request: Request,
    response: Response,
) -> ProblemDetail:
    response.headers["Cache-Control"] = "private, no-store"
    try:
        return with_execution_availability(request, await service(request).detail_by_slug(slug))
    except ProblemUnavailable:
        raise HTTPException(404, "problem unavailable") from None


@router.get("/overview")
async def catalog_overview(request: Request) -> CatalogOverview:
    """Enabled problems with published active versions, tag frequencies and six latest versions."""
    return await service(request).overview()
