"""Administrator and captain authoring for learning publications."""

from collections.abc import Awaitable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from kf_oj.api.dependencies import current_principal, unsafe_principal
from kf_oj.api.v1.learning import service
from kf_oj.contracts.learning import (
    EditOfficialTraining,
    EditTrainingPublication,
    ManagedTrainingDetail,
    ManagedTrainingPage,
    TrainingPublicationStatus,
)
from kf_oj.modules.identity.public import AdministrationDenied, AuthenticationFailed, Principal
from kf_oj.modules.learning.public import LearningUnavailable, TrainingSourceUnavailable
from kf_oj.modules.teams.public import TeamPermissionDenied

router = APIRouter(tags=["learning"])
Reader = Annotated[Principal, Depends(current_principal)]
Writer = Annotated[Principal, Depends(unsafe_principal)]
Offset = Annotated[int, Query(ge=0, le=2147483647)]
_OFFICIAL = "/admin/official-trainings"
_TEAM = "/teams/{team_id}/trainings"


async def _manage[Result](operation: Awaitable[Result]) -> Result:
    try:
        return await operation
    except AuthenticationFailed:
        raise HTTPException(401, "authentication required") from None
    except AdministrationDenied:
        raise HTTPException(403, "administrator required") from None
    except TeamPermissionDenied:
        raise HTTPException(403, "team role required") from None
    except TrainingSourceUnavailable:
        raise HTTPException(404, "training unavailable") from None
    except LearningUnavailable:
        raise HTTPException(409, "training includes unavailable or duplicate problems") from None


@router.get(_OFFICIAL, response_model=ManagedTrainingPage)
async def managed_official_trainings(request: Request, principal: Reader, offset: Offset = 0):
    return await _manage(
        service(request).managed_training_page(principal, request.app.state.identity, None, offset)
    )


@router.post(_OFFICIAL, response_model=ManagedTrainingDetail, status_code=201)
async def create_official_training(body: EditOfficialTraining, request: Request, principal: Writer):
    return await _manage(
        service(request).save_managed_training(
            principal, request.app.state.identity, None, None, body
        )
    )


@router.get(_OFFICIAL + "/{training_id}", response_model=ManagedTrainingDetail)
async def managed_official_training(training_id: UUID, request: Request, principal: Reader):
    return await _manage(
        service(request).managed_training(principal, request.app.state.identity, None, training_id)
    )


@router.put(_OFFICIAL + "/{training_id}", response_model=ManagedTrainingDetail)
async def edit_official_training(
    training_id: UUID, body: EditOfficialTraining, request: Request, principal: Writer
):
    return await _manage(
        service(request).save_managed_training(
            principal, request.app.state.identity, None, training_id, body
        )
    )


@router.patch(_OFFICIAL + "/{training_id}", status_code=204)
async def set_official_training_status(
    training_id: UUID, body: TrainingPublicationStatus, request: Request, principal: Writer
) -> None:
    await _manage(
        service(request).set_managed_training_status(
            principal,
            request.app.state.identity,
            None,
            training_id,
            "published" if body.published else "unpublished",
        )
    )


@router.delete(_OFFICIAL + "/{training_id}", status_code=204)
async def delete_official_training(training_id: UUID, request: Request, principal: Writer) -> None:
    await _manage(
        service(request).set_managed_training_status(
            principal, request.app.state.identity, None, training_id, "deleted"
        )
    )


@router.get(_TEAM + "/manage", response_model=ManagedTrainingPage)
async def managed_team_trainings(
    team_id: UUID, request: Request, principal: Reader, offset: Offset = 0
):
    return await _manage(
        service(request).managed_training_page(
            principal, request.app.state.identity, team_id, offset
        )
    )


@router.get(_TEAM + "/manage/{training_id}", response_model=ManagedTrainingDetail)
async def managed_team_training(
    team_id: UUID, training_id: UUID, request: Request, principal: Reader
):
    return await _manage(
        service(request).managed_training(
            principal, request.app.state.identity, team_id, training_id
        )
    )


@router.post(_TEAM, response_model=ManagedTrainingDetail, status_code=201)
async def create_team_training(
    team_id: UUID, body: EditTrainingPublication, request: Request, principal: Writer
):
    return await _manage(
        service(request).save_managed_training(
            principal, request.app.state.identity, team_id, None, body
        )
    )


@router.put(_TEAM + "/{training_id}", response_model=ManagedTrainingDetail)
async def edit_team_training(
    team_id: UUID,
    training_id: UUID,
    body: EditTrainingPublication,
    request: Request,
    principal: Writer,
):
    return await _manage(
        service(request).save_managed_training(
            principal, request.app.state.identity, team_id, training_id, body
        )
    )


@router.patch(_TEAM + "/{training_id}", status_code=204)
async def set_team_training_status(
    team_id: UUID,
    training_id: UUID,
    body: TrainingPublicationStatus,
    request: Request,
    principal: Writer,
) -> None:
    await _manage(
        service(request).set_managed_training_status(
            principal,
            request.app.state.identity,
            team_id,
            training_id,
            "published" if body.published else "unpublished",
        )
    )
