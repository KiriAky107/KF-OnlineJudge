from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

from kf_oj.api.dependencies import current_principal, identity_service, unsafe_principal
from kf_oj.contracts.assistant_api import AdminAssistantApi, AssistantApiProbe, SaveAssistantApi
from kf_oj.contracts.site import SiteBranding, SiteSettings
from kf_oj.core.secret_cipher import SecretCipherUnavailable
from kf_oj.infra.model_endpoint import ModelEndpointBlocked
from kf_oj.modules.identity.public import AdministrationDenied, Principal
from kf_oj.modules.identity.service import IdentityService
from kf_oj.modules.learning.assistant_api import AssistantApi, AssistantKeyReplacementRequired

router = APIRouter(tags=["system-settings"])
admin = APIRouter(
    prefix="/admin/settings",
    responses={
        401: {"description": "Session required"},
        403: {"description": "Super administrator required"},
    },
)
Identity = Annotated[IdentityService, Depends(identity_service)]
Reader = Annotated[Principal, Depends(current_principal)]
Writer = Annotated[Principal, Depends(unsafe_principal)]


def assistant_api(request: Request) -> AssistantApi:
    service = getattr(request.app.state, "assistant_api", None)
    if service is None:
        raise HTTPException(503, "model settings unavailable")
    return service


Assistant = Annotated[AssistantApi, Depends(assistant_api)]


async def result(operation):
    try:
        return await operation
    except AdministrationDenied:
        raise HTTPException(403, "super administrator required") from None
    except AssistantKeyReplacementRequired:
        raise HTTPException(
            409, "replace or clear the model credential when changing its URL"
        ) from None
    except ModelEndpointBlocked:
        raise HTTPException(422, "invalid model endpoint") from None
    except SecretCipherUnavailable:
        raise HTTPException(503, "model credential storage unavailable") from None


@router.get("/site/branding")
async def site_branding(identity: Identity) -> SiteBranding:
    return await identity.site_branding()


@admin.get("/site")
async def read_site_settings(identity: Identity, principal: Reader) -> SiteSettings:
    return await result(identity.site_settings(principal))


@admin.put("/site")
async def save_site_settings(
    body: SiteSettings, identity: Identity, principal: Writer
) -> SiteSettings:
    return await result(identity.site_settings(principal, body))


@admin.get("/assistant-api")
async def read_assistant_api(
    service: Assistant, identity: Identity, principal: Reader
) -> AdminAssistantApi:
    return await result(service.admin_settings(identity, principal))


@admin.put(
    "/assistant-api",
    responses={
        409: {"description": "Changing the destination requires replacing or clearing the key"}
    },
)
async def save_assistant_api(
    body: SaveAssistantApi, service: Assistant, identity: Identity, principal: Writer
) -> AdminAssistantApi:
    return await result(service.admin_settings(identity, principal, body))


@admin.post("/assistant-api/test")
async def test_assistant_api(
    service: Assistant, identity: Identity, principal: Writer
) -> AssistantApiProbe:
    return await result(service.probe(identity, principal))


router.include_router(admin)
