from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response

from kf_oj.api.dependencies import current_principal, identity_service, unsafe_principal
from kf_oj.contracts.batch_accounts import (
    AccountRow,
    BatchPasswordDetail,
    BatchPasswordStatus,
    GenerateAccounts,
    GeneratedAccountRow,
    ImportAccounts,
    SetBatchPassword,
)
from kf_oj.modules.identity.batch import BatchInputError, BatchKeyUnavailable
from kf_oj.modules.identity.public import AdministrationDenied, LoginThrottled, Principal
from kf_oj.modules.identity.service import IdentityService

router = APIRouter(
    prefix="/admin/accounts",
    tags=["batch-accounts"],
    responses={
        401: {"description": "Session required"},
        403: {"description": "Administrator required"},
    },
)
Identity = Annotated[IdentityService, Depends(identity_service)]
Reader = Annotated[Principal, Depends(current_principal)]
Writer = Annotated[Principal, Depends(unsafe_principal)]


async def result(operation):
    try:
        return await operation
    except AdministrationDenied:
        raise HTTPException(403, "administrator required") from None
    except BatchInputError as error:
        raise HTTPException(422, str(error)) from None
    except BatchKeyUnavailable:
        raise HTTPException(503, "batch password key unavailable") from None
    except LoginThrottled:
        raise HTTPException(429, "registration temporarily busy") from None


@router.get("/default-password")
async def batch_password_status(
    identity: Identity, principal: Reader, response: Response
) -> BatchPasswordDetail:
    response.headers["Cache-Control"] = "no-store"
    return await result(identity.batch.settings(principal))


@router.put("/default-password")
async def set_batch_password(
    body: SetBatchPassword, identity: Identity, principal: Writer
) -> BatchPasswordStatus:
    return await result(identity.batch.settings(principal, body))


@router.post("/import")
async def import_accounts(
    body: ImportAccounts, identity: Identity, principal: Writer
) -> list[AccountRow]:
    """Accept one CSV record per line. Preview validates format without writing."""
    return await result(identity.batch.import_csv(principal, body))


@router.post("/generate")
async def generate_accounts(
    body: GenerateAccounts, identity: Identity, principal: Writer
) -> list[GeneratedAccountRow]:
    """Return a random initial password only for accounts created by this request."""
    return await result(identity.batch.generate(principal, body))
