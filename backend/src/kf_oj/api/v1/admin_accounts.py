from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response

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
from kf_oj.contracts.identity import (
    AccountRole,
    ChangeAuthority,
    ManagedAccount,
    ManagedAccounts,
    PublicRegistration,
)
from kf_oj.core.secret_cipher import SecretCipherUnavailable
from kf_oj.modules.identity.authority import AccountMissing, SelfLockDenied
from kf_oj.modules.identity.batch import BatchInputError
from kf_oj.modules.identity.public import (
    AdministrationDenied,
    DefaultPasswordUnavailable,
    LoginThrottled,
    Principal,
)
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
    except AdministrationDenied as error:
        raise HTTPException(403, str(error)) from None
    except BatchInputError as error:
        raise HTTPException(422, str(error)) from None
    except SecretCipherUnavailable:
        raise HTTPException(503, "batch password key unavailable") from None
    except LoginThrottled:
        raise HTTPException(429, "account operation temporarily busy") from None


@router.get(
    "/public-registration", responses={403: {"description": "Super administrator required"}}
)
async def public_registration(
    identity: Identity, principal: Reader, response: Response
) -> PublicRegistration:
    response.headers["Cache-Control"] = "no-store"
    return await result(identity.admin_registration(principal))


@router.put(
    "/public-registration", responses={403: {"description": "Super administrator required"}}
)
async def set_public_registration(
    body: PublicRegistration, identity: Identity, principal: Writer
) -> PublicRegistration:
    return await result(identity.admin_registration(principal, body))


@router.get("/default-password", responses={403: {"description": "Super administrator required"}})
async def batch_password_status(
    identity: Identity, principal: Reader, response: Response
) -> BatchPasswordDetail:
    response.headers["Cache-Control"] = "no-store"
    return await result(identity.batch.settings(principal))


@router.put("/default-password", responses={403: {"description": "Super administrator required"}})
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


@router.get("")
async def accounts(
    identity: Identity,
    principal: Reader,
    response: Response,
    search: Annotated[str, Query(max_length=254)] = "",
    role: AccountRole | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> ManagedAccounts:
    response.headers["Cache-Control"] = "no-store"
    return await result(identity.accounts(principal, search.strip(), role, offset, limit))


@router.patch(
    "/{account_id}",
    responses={
        403: {"description": "Super administrator required"},
        404: {"description": "Account unavailable"},
        409: {"description": "Cannot disable or demote the acting super administrator"},
    },
)
async def edit_account(
    account_id: UUID, body: ChangeAuthority, identity: Identity, principal: Writer
) -> ManagedAccount:
    try:
        return await result(identity.edit_account(principal, account_id, body))
    except AccountMissing:
        raise HTTPException(404, "account unavailable") from None
    except SelfLockDenied:
        raise HTTPException(409, "cannot demote or disable own account") from None


@router.post(
    "/{account_id}/reset-default-password",
    status_code=204,
    responses={
        403: {"description": "Super administrator required"},
        404: {"description": "Account unavailable"},
        409: {"description": "Self-reset forbidden or default password unavailable"},
        429: {"description": "Password hashing capacity exhausted"},
        503: {"description": "Default password key unavailable"},
    },
)
async def reset_default_password(account_id: UUID, identity: Identity, principal: Writer) -> None:
    """Reset the account to the configured default and revoke its active sessions."""
    try:
        await result(identity.reset_default_password(principal, account_id))
    except AccountMissing:
        raise HTTPException(404, "account unavailable") from None
    except SelfLockDenied:
        raise HTTPException(409, "cannot reset own password to default") from None
    except DefaultPasswordUnavailable as error:
        raise HTTPException(409, str(error)) from None
