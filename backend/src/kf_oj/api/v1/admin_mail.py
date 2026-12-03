from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response

from kf_oj.api.dependencies import current_principal, identity_service, unsafe_principal
from kf_oj.contracts.mail import AdminSmtp, MailRecipient, SaveSmtp
from kf_oj.modules.identity.mail import MailConfigurationError, MailUnavailable
from kf_oj.modules.identity.public import AdministrationDenied, Principal
from kf_oj.modules.identity.service import IdentityService

router = APIRouter(
    prefix="/admin/smtp",
    tags=["registration-mail"],
    responses={
        401: {"description": "Session required"},
        403: {"description": "Super administrator required"},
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
    except MailConfigurationError as error:
        raise HTTPException(422, str(error)) from None
    except MailUnavailable as error:
        raise HTTPException(503, str(error)) from None


@router.get("")
async def read_smtp(identity: Identity, principal: Reader) -> AdminSmtp:
    return await result(identity.mail.settings(principal))


@router.put("")
async def save_smtp(body: SaveSmtp, identity: Identity, principal: Writer) -> AdminSmtp:
    return await result(identity.mail.settings(principal, body))


@router.post("/test", status_code=204)
async def test_smtp(body: MailRecipient, identity: Identity, principal: Writer) -> Response:
    await result(identity.mail.test(principal, body.email))
    return Response(status_code=204)
