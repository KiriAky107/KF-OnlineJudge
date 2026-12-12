from collections.abc import Awaitable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from kf_oj.api.dependencies import (
    SESSION_COOKIE,
    current_principal,
    identity_service,
    optional_principal,
    trusted_origin,
    unsafe_principal,
)
from kf_oj.contracts.identity import (
    AccountCapabilities,
    AccountSecurityPolicy,
    BindEmail,
    ChangePassword,
    CurrentUser,
    LoginRequest,
    LoginResponse,
    ProfilePrivacy,
    RegisterRequest,
    RegistrationPolicy,
    UpdateNickname,
    UpdateProfileSectionVisibility,
    UpdateSignature,
    Username,
)
from kf_oj.contracts.mail import CodeSent, MailRecipient
from kf_oj.contracts.profiles import ProfileDetails
from kf_oj.infra.raster import MEDIA_TYPES
from kf_oj.modules.contests.public import profile_rating
from kf_oj.modules.identity.mail import (
    RESEND_SECONDS,
    InvalidCode,
    MailLimited,
    MailUnavailable,
    VerificationDisabled,
)
from kf_oj.modules.identity.public import (
    AuthenticationFailed,
    EmailTaken,
    LoginThrottled,
    Principal,
    PrivateProfile,
    UsernameTaken,
)
from kf_oj.modules.identity.service import (
    EmailRequired,
    IdentityService,
    IncorrectPassword,
    IssuedSession,
    RegistrationDisabled,
)
from kf_oj.modules.learning.public import profile_notes, profile_trainings
from kf_oj.modules.submissions.public import (
    profile_achievements,
    profile_activity,
    profile_recent_solved,
    profile_submissions,
)

router = APIRouter(prefix="/auth", tags=["identity"])


def current_user(principal: Principal) -> CurrentUser:
    return CurrentUser(
        id=principal.account_id,
        username=principal.username,
        nickname=principal.nickname,
        signature=principal.signature,
        email=principal.email,
        avatar_id=principal.avatar_id,
        profile_private=principal.profile_private,
        public_notes=principal.public_notes,
        public_submissions=principal.public_submissions,
        public_achievements=principal.public_achievements,
        role=principal.role,
        muted=principal.muted,
        capabilities=AccountCapabilities(
            problem_maintenance=principal.can_maintain_problems,
            authorization_version=str(principal.authorization_version),
        ),
    )


def _check_login_origin(request: Request) -> None:
    if request.app.state.settings.login_require_trusted_origin:
        trusted_origin(request)


def direct_peer(request: Request) -> str:
    return request.client.host if request.client else ""


def _require_json(request: Request) -> None:
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/json":
        raise HTTPException(415, "JSON request required")


@router.get("/register")
async def registration_policy(request: Request) -> RegistrationPolicy:
    if request.app.state.settings.database_url is None:
        return RegistrationPolicy(enabled=False, email_verification_required=False)
    return await identity_service(request).registration_policy()


@router.post(
    "/register",
    status_code=201,
    dependencies=[Depends(trusted_origin), Depends(_require_json)],
    responses={
        403: {"description": "Public registration disabled or origin rejected"},
        409: {"description": "Username or verified email already taken"},
        429: {"description": "Registration temporarily busy"},
    },
)
async def register(
    body: RegisterRequest,
    request: Request,
    identity: Annotated[IdentityService, Depends(identity_service)],
) -> CurrentUser:
    await request.app.state.redis.require_budget(
        "register", direct_peer(request), limit=10, seconds=900
    )
    try:
        principal = await identity.register(body)
    except RegistrationDisabled:
        raise HTTPException(403, "public registration disabled") from None
    except InvalidCode:
        raise HTTPException(422, "invalid or expired email code") from None
    except EmailTaken:
        raise HTTPException(409, "email already registered") from None
    except MailUnavailable:
        raise HTTPException(503, "registration email unavailable") from None
    except UsernameTaken:
        raise HTTPException(409, "username already taken") from None
    except LoginThrottled:
        raise HTTPException(429, "registration temporarily busy") from None
    except ValueError:
        raise HTTPException(422, "invalid request") from None
    return current_user(principal)


@router.post(
    "/register/code",
    dependencies=[Depends(trusted_origin), Depends(_require_json)],
    responses={
        403: {"description": "Registration verification disabled or origin rejected"},
        429: {"description": "Send limit reached"},
        503: {"description": "Delivery unavailable"},
    },
)
async def send_registration_code(
    body: MailRecipient,
    request: Request,
    identity: Annotated[IdentityService, Depends(identity_service)],
) -> CodeSent:
    try:
        await identity.send_registration_code(body.email, direct_peer(request))
    except RegistrationDisabled:
        raise HTTPException(403, "public registration disabled") from None
    except VerificationDisabled:
        raise HTTPException(403, "email verification disabled") from None
    except MailLimited as error:
        raise HTTPException(
            429, "email send limited", headers={"Retry-After": str(error.retry_after)}
        ) from None
    except MailUnavailable:
        raise HTTPException(503, "registration email unavailable") from None
    return CodeSent(retry_after_seconds=RESEND_SECONDS)


@router.post(
    "/login",
    response_model=LoginResponse,
    dependencies=[Depends(_check_login_origin), Depends(_require_json)],
)
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    identity: Annotated[IdentityService, Depends(identity_service)],
) -> LoginResponse:
    try:
        issued = await identity.login(
            body.username,
            body.password.get_secret_value(),
            peer=direct_peer(request),
        )
    except LoginThrottled as error:
        raise HTTPException(
            429, "login temporarily limited", headers={"Retry-After": str(error.retry_after)}
        ) from None
    except (AuthenticationFailed, ValueError):
        raise HTTPException(401, "invalid credentials") from None
    return _session_response(issued, request, response)


def _session_response(issued: IssuedSession, request: Request, response: Response) -> LoginResponse:
    settings = request.app.state.settings
    response.set_cookie(
        SESSION_COOKIE,
        issued.token,
        max_age=settings.session_lifetime_seconds,
        httponly=True,
        secure=settings.environment == "production",
        samesite="strict",
        path="/api/v1",
    )
    response.set_cookie(
        "kf_csrf",
        issued.csrf_token,
        max_age=settings.session_lifetime_seconds,
        httponly=False,
        secure=settings.environment == "production",
        samesite="strict",
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    return LoginResponse(
        user=current_user(issued.principal),
        expires_at=issued.expires_at,
        csrf_token=issued.csrf_token,
    )


@router.get("/me", response_model=CurrentUser)
async def me(response: Response, principal: Annotated[Principal, Depends(current_principal)]):
    response.headers["Cache-Control"] = "no-store"
    return current_user(principal)


@router.get(
    "/users/{username}",
    responses={
        403: {"description": "Private profile"},
        404: {"description": "Public profile unavailable"},
    },
)
async def public_profile(
    username: Username,
    viewer: Annotated[Principal | None, Depends(optional_principal)],
    response: Response,
    identity: Annotated[IdentityService, Depends(identity_service)],
) -> ProfileDetails:
    response.headers["Cache-Control"] = "private, no-store"
    async with identity.sessions() as db:
        try:
            result = await identity.public_profile(db, username, viewer)
        except PrivateProfile:
            raise HTTPException(
                403, "profile is private", headers={"Cache-Control": "no-store"}
            ) from None
        if result is None:
            raise HTTPException(404, "profile unavailable")
        owner_id, profile = result
        is_owner = viewer is not None and viewer.account_id == owner_id
        return ProfileDetails(
            **profile.model_dump(),
            is_owner=is_owner,
            activity=await profile_activity(db, owner_id, is_owner=is_owner),
            contest_rating=await profile_rating(db, owner_id, is_owner=is_owner),
            notes=await profile_notes(db, owner_id, is_owner=is_owner)
            if is_owner or profile.public_notes
            else (),
            recent_submissions=await profile_submissions(db, owner_id, is_owner=is_owner)
            if is_owner or profile.public_submissions
            else (),
            recent_solved=await profile_recent_solved(db, owner_id) if is_owner else (),
            achievements=await profile_achievements(db, owner_id, is_owner=is_owner)
            if is_owner or profile.public_achievements
            else (),
            public_trainings=await profile_trainings(db, owner_id),
        )


@router.put(
    "/me/nickname",
    responses={
        401: {"description": "Session required"},
        403: {"description": "Trusted origin and CSRF token required"},
    },
)
async def set_nickname(
    body: UpdateNickname,
    principal: Annotated[Principal, Depends(unsafe_principal)],
    identity: Annotated[IdentityService, Depends(identity_service)],
) -> CurrentUser:
    try:
        return current_user(await identity.set_nickname(principal, body.nickname))
    except AuthenticationFailed:
        raise HTTPException(401, "authentication required") from None


@router.post("/logout", status_code=204, dependencies=[Depends(unsafe_principal)])
async def logout(
    request: Request, identity: Annotated[IdentityService, Depends(identity_service)]
) -> Response:
    try:
        await identity.logout(request.cookies[SESSION_COOKIE], request.headers["x-csrf-token"])
    except AuthenticationFailed:
        raise HTTPException(401, "authentication required") from None
    response = Response(status_code=204, headers={"Cache-Control": "no-store"})
    response.delete_cookie(
        SESSION_COOKIE,
        path="/api/v1",
        httponly=True,
        secure=request.app.state.settings.environment == "production",
        samesite="strict",
    )
    response.delete_cookie(
        "kf_csrf",
        path="/",
        secure=request.app.state.settings.environment == "production",
        samesite="strict",
    )
    return response


Writer = Annotated[Principal, Depends(unsafe_principal)]
Identity = Annotated[IdentityService, Depends(identity_service)]


@router.put("/me/privacy")
async def set_privacy(body: ProfilePrivacy, principal: Writer, identity: Identity) -> CurrentUser:
    try:
        return current_user(await identity.set_privacy(principal, body.profile_private))
    except AuthenticationFailed:
        raise HTTPException(401, "authentication required") from None


@router.patch("/me/privacy")
async def set_section_visibility(
    body: UpdateProfileSectionVisibility, principal: Writer, identity: Identity
) -> CurrentUser:
    try:
        return current_user(await identity.set_section_visibility(principal, body))
    except AuthenticationFailed:
        raise HTTPException(401, "authentication required") from None


async def security_action[T](operation: Awaitable[T]) -> T:
    try:
        return await operation
    except AuthenticationFailed:
        raise HTTPException(401, "authentication required") from None
    except VerificationDisabled:
        raise HTTPException(403, "account email verification disabled") from None
    except EmailTaken:
        raise HTTPException(409, "email already registered") from None
    except EmailRequired:
        raise HTTPException(422, "bind an email before changing your password") from None
    except InvalidCode:
        raise HTTPException(422, "invalid or expired email code") from None
    except IncorrectPassword:
        raise HTTPException(422, "incorrect current password") from None
    except LoginThrottled:
        raise HTTPException(429, "password verification busy") from None
    except ValueError:
        raise HTTPException(422, "invalid request") from None
    except MailLimited as error:
        raise HTTPException(
            429, "email send limited", headers={"Retry-After": str(error.retry_after)}
        ) from None
    except MailUnavailable:
        raise HTTPException(503, "account email unavailable") from None


@router.put("/me/signature")
async def set_signature(
    body: UpdateSignature, principal: Writer, identity: Identity
) -> CurrentUser:
    try:
        return current_user(await identity.set_signature(principal, body.signature))
    except AuthenticationFailed:
        raise HTTPException(401, "authentication required") from None


@router.get("/me/security-policy", dependencies=[Depends(current_principal)])
async def security_policy(identity: Identity, response: Response) -> AccountSecurityPolicy:
    response.headers["Cache-Control"] = "no-store"
    return AccountSecurityPolicy(
        email_verification_required=await identity.email_verification_required()
    )


@router.post("/me/email/code")
async def send_email_code(
    body: MailRecipient, request: Request, principal: Writer, identity: Identity
) -> CodeSent:
    await security_action(
        identity.send_account_code(
            principal, direct_peer(request), purpose="email", email=body.email
        )
    )
    return CodeSent(retry_after_seconds=RESEND_SECONDS)


@router.put("/me/email")
async def bind_email(body: BindEmail, principal: Writer, identity: Identity) -> CurrentUser:
    return current_user(await security_action(identity.bind_email(principal, body)))


@router.post("/me/password/code")
async def send_password_code(request: Request, principal: Writer, identity: Identity) -> CodeSent:
    await security_action(
        identity.send_account_code(principal, direct_peer(request), purpose="password")
    )
    return CodeSent(retry_after_seconds=RESEND_SECONDS)


@router.put("/me/password")
async def change_password(
    body: ChangePassword,
    request: Request,
    response: Response,
    principal: Writer,
    identity: Identity,
) -> LoginResponse:
    issued = await security_action(identity.change_password(principal, body))
    return _session_response(issued, request, response)


@router.put(
    "/me/avatar",
    responses={
        413: {"description": "Image exceeds 2 MiB"},
        415: {"description": "Unsupported image media type"},
        422: {"description": "Invalid or oversized image dimensions, animation or corrupt data"},
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                media: {"schema": {"type": "string", "format": "binary"}} for media in MEDIA_TYPES
            },
        }
    },
)
async def upload_avatar(request: Request, principal: Writer, identity: Identity) -> CurrentUser:
    media = request.headers.get("content-type", "").partition(";")[0]
    if media not in MEDIA_TYPES:
        raise HTTPException(415, "invalid avatar")
    try:
        updated = await identity.set_avatar(principal, await request.body(), media)
    except AuthenticationFailed:
        raise HTTPException(401, "authentication required") from None
    except ValueError:
        raise HTTPException(422, "invalid avatar") from None
    return current_user(updated)


@router.get(
    "/avatars/{avatar_id}",
    response_class=Response,
    responses={
        200: {"content": {"image/webp": {"schema": {"type": "string", "format": "binary"}}}}
    },
)
async def avatar(avatar_id: UUID, identity: Identity) -> Response:
    data = await identity.avatar(avatar_id)
    if data is None:
        raise HTTPException(404, "avatar unavailable")
    return Response(data, media_type="image/webp", headers={"X-Content-Type-Options": "nosniff"})
