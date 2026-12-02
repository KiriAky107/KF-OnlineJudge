"""Administrator-only learning observations and diagnostic evidence."""

from collections.abc import Awaitable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from kf_oj.api.dependencies import current_principal
from kf_oj.contracts.learning_observations import (
    DiagnosticCohort,
    DiagnosticExecutionEvidence,
    DiagnosticObservations,
    PracticeObservations,
)
from kf_oj.modules.identity.public import AdministrationDenied, AuthenticationFailed, Principal
from kf_oj.modules.learning.observations import LearningObservations

router = APIRouter(
    prefix="/admin/learning",
    tags=["admin-learning"],
    responses={
        401: {"description": "Active session required"},
        403: {"description": "Administrator required"},
    },
)

Reader = Annotated[Principal, Depends(current_principal)]
Window = Annotated[int, Query(ge=1, le=90)]


def _service(request: Request) -> LearningObservations:
    service = getattr(request.app.state, "learning_observations", None)
    if service is None:
        raise HTTPException(503, "learning observations unavailable")
    return service


Service = Annotated[LearningObservations, Depends(_service)]


async def _read[Result](operation: Awaitable[Result]) -> Result:
    try:
        return await operation
    except AuthenticationFailed:
        raise HTTPException(401, "authentication required") from None
    except AdministrationDenied:
        raise HTTPException(403, "administrator required") from None


@router.get("/diagnostics", response_model=DiagnosticObservations)
async def diagnostic_observations(
    principal: Reader, service: Service, days: Window = 30, cohort: DiagnosticCohort = "all"
):
    """Group completed diagnostic requests by method and verified submission-review linkage.

    An unlinked request has no verified review reference. Independent work requires
    separate controlled evidence.
    """
    return await _read(service.diagnostics(principal, days, cohort))


@router.get(
    "/diagnostics/{owner_id}/{request_id}",
    response_model=DiagnosticExecutionEvidence,
    responses={404: {"description": "No recorded execution outcome for this owner and request"}},
)
async def diagnostic_evidence(
    owner_id: UUID, request_id: UUID, principal: Reader, service: Service
) -> DiagnosticExecutionEvidence:
    """Read the recorded result, execution configuration and linked review for one diagnostic."""
    evidence = await _read(service.diagnostic_evidence(principal, owner_id, request_id))
    if evidence is None:
        raise HTTPException(404, "diagnostic evidence unavailable")
    return evidence


@router.get("/practice", response_model=PracticeObservations)
async def practice_observations(principal: Reader, service: Service, days: Window = 30):
    """Report self-test comparisons, assistant draft saves and seven-day follow-up separately."""
    return await _read(service.practice(principal, days))
