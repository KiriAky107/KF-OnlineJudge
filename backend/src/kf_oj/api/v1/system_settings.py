from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from kf_oj.api.dependencies import Assistant, current_principal, identity_service, unsafe_principal
from kf_oj.contracts.assistant_api import AdminAssistantApi, AssistantApiProbe, SaveAssistantApi
from kf_oj.contracts.site import SiteBranding, SiteImageDigest, SiteImageKind, SiteSettings
from kf_oj.core.secret_cipher import SecretCipherUnavailable
from kf_oj.infra.model_endpoint import ModelEndpointBlocked
from kf_oj.modules.identity.public import AdministrationDenied, Principal
from kf_oj.modules.identity.service import IdentityService
from kf_oj.modules.identity.site_images import PNG, SITE_IMAGE_TYPES, SVG
from kf_oj.modules.learning.assistant_api import AssistantKeyReplacementRequired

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
async def site_branding(identity: Identity, response: Response) -> SiteBranding:
    response.headers["Cache-Control"] = "no-store"
    return await identity.site_branding()


@router.get(
    "/site/branding/{kind}/{digest}",
    response_class=Response,
    responses={
        200: {
            "content": {
                media: {"schema": {"type": "string", "format": "binary"}} for media in (PNG, SVG)
            }
        },
        404: {"description": "Site image unavailable"},
    },
)
async def site_image(kind: SiteImageKind, digest: SiteImageDigest, identity: Identity) -> Response:
    image = await identity.site_image(kind, digest)
    if image is None:
        raise HTTPException(404, "site image unavailable")
    media_type, content = image
    return Response(
        content,
        media_type=media_type,
        headers={
            "Cache-Control": "public, max-age=31536000, immutable",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "X-Content-Type-Options": "nosniff",
        },
    )


@admin.get("/site")
async def read_site_settings(identity: Identity, principal: Reader) -> SiteBranding:
    return await result(identity.site_settings(principal))


@admin.put("/site")
async def save_site_settings(
    body: SiteSettings, identity: Identity, principal: Writer
) -> SiteBranding:
    return await result(identity.site_settings(principal, body))


@admin.put(
    "/site/{kind}",
    responses={
        413: {"description": "Image exceeds 512 KiB"},
        415: {"description": "Unsupported media type for this site image"},
        422: {"description": "Invalid image or unsafe SVG"},
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                media: {"schema": {"type": "string", "format": "binary"}}
                for media in dict.fromkeys(SITE_IMAGE_TYPES["logo"] + SITE_IMAGE_TYPES["favicon"])
            },
        }
    },
)
async def upload_site_image(
    kind: SiteImageKind, request: Request, identity: Identity, principal: Writer
) -> SiteBranding:
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type not in SITE_IMAGE_TYPES[kind]:
        raise HTTPException(415, "unsupported site image media type")
    try:
        return await result(
            identity.set_site_image(principal, kind, (media_type, await request.body()))
        )
    except ValueError:
        raise HTTPException(422, "invalid or unsafe site image") from None


@admin.delete("/site/{kind}")
async def reset_site_image(
    kind: SiteImageKind, identity: Identity, principal: Writer
) -> SiteBranding:
    return await result(identity.set_site_image(principal, kind))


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
