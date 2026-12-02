from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from kf_oj.api.dependencies import (
    SESSION_COOKIE,
    current_principal,
    identity_service,
    trusted_origin,
    unsafe_principal,
)
from kf_oj.contracts.identity import (
    AccountCapabilities,
    CurrentUser,
    LoginRequest,
    LoginResponse,
    RegistrationPolicy,
)
from kf_oj.modules.identity.public import (
    AuthenticationFailed,
    LoginThrottled,
    Principal,
    UsernameTaken,
)
from kf_oj.modules.identity.service import IdentityService

router = APIRouter(prefix="/auth", tags=["identity"])


def current_user(principal: Principal) -> CurrentUser:
    return CurrentUser(
        id=principal.account_id,
        username=principal.username,
        capabilities=AccountCapabilities(
            problem_maintenance=principal.can_maintain_problems,
            authorization_version=str(principal.authorization_version),
        ),
    )


def _check_login_origin(request: Request) -> None:
    if request.app.state.settings.login_require_trusted_origin:
        trusted_origin(request)


def _require_json(request: Request) -> None:
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/json":
        raise HTTPException(415, "JSON request required")


@router.get("/register")
async def registration_policy(request: Request) -> RegistrationPolicy:
    return RegistrationPolicy(enabled=request.app.state.settings.public_registration_enabled)


def _require_public_registration(request: Request) -> None:
    if not request.app.state.settings.public_registration_enabled:
        raise HTTPException(403, "public registration disabled")
    trusted_origin(request)


@router.post(
    "/register",
    status_code=201,
    dependencies=[Depends(_require_public_registration), Depends(_require_json)],
    responses={
        403: {"description": "Public registration disabled or origin rejected"},
        409: {"description": "Username already taken"},
        429: {"description": "Registration temporarily busy"},
    },
)
async def register(
    body: LoginRequest, identity: Annotated[IdentityService, Depends(identity_service)]
) -> CurrentUser:
    try:
        principal = await identity.create_account(body.username, body.password.get_secret_value())
    except UsernameTaken:
        raise HTTPException(409, "username already taken") from None
    except LoginThrottled:
        raise HTTPException(429, "registration temporarily busy") from None
    except ValueError:
        raise HTTPException(422, "invalid request") from None
    return current_user(principal)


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
            peer=request.client.host if request.client else "",
        )
    except LoginThrottled:
        raise HTTPException(
            429, "login temporarily limited", headers={"Retry-After": "900"}
        ) from None
    except (AuthenticationFailed, ValueError):
        raise HTTPException(401, "invalid credentials") from None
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
