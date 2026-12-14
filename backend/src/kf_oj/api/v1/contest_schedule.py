from collections.abc import Awaitable
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response
from pydantic import AwareDatetime

from kf_oj.api.dependencies import (
    contest_client_ip,
    current_principal,
    optional_principal,
    unsafe_principal,
)
from kf_oj.api.v1.problems import (
    IMAGE_RESPONSE,
    ImageDigest,
    image_response,
    with_execution_availability,
)
from kf_oj.contracts.contests import (
    ConfirmContestRegistration,
    ContestAccountBatch,
    ContestAgentAccess,
    ContestAnnouncement,
    ContestEditorPolicy,
    ContestEditorProblem,
    ContestFormat,
    ContestInbox,
    ContestMessageRef,
    ContestPolicyDetail,
    ContestQuestion,
    ContestRegistration,
    ContestRegistrationCaptcha,
    ContestRegistrations,
    ContestReply,
    ContestResolver,
    ContestSchedule,
    ContestSchedulePage,
    ContestStandings,
    ContestSubmissionPage,
    ContestUnfreeze,
    DisabledContestAccounts,
    GenerateContestAccounts,
    ParticipationMode,
    PublishContest,
    UpdateContestEditorPolicy,
)
from kf_oj.contracts.problems import ProblemDetail
from kf_oj.core.secret_cipher import SecretCipherUnavailable
from kf_oj.modules.contests import messages
from kf_oj.modules.contests.public import ContestAccessDenied, agent_access
from kf_oj.modules.contests.schedule import (
    ContestSchedules,
    InvalidRegistrationCaptcha,
    ScheduleConflict,
    ScheduleUnavailable,
)
from kf_oj.modules.identity.public import (
    AdministrationDenied,
    AuthenticationFailed,
    DefaultPasswordUnavailable,
    LoginThrottled,
    Principal,
    UsernameTaken,
)
from kf_oj.modules.problems.public import ProblemUnavailable

router = APIRouter(tags=["contest-schedule"])


def service(request: Request) -> ContestSchedules:
    schedules = getattr(request.app.state, "contest_schedules", None)
    if schedules is None:
        raise HTTPException(503, "contest service unavailable")
    return schedules


Schedules = Annotated[ContestSchedules, Depends(service)]
Reader = Annotated[Principal, Depends(current_principal)]
Writer = Annotated[Principal, Depends(unsafe_principal)]
Visitor = Annotated[Principal | None, Depends(optional_principal)]
ClientIP = Annotated[str | None, Depends(contest_client_ip)]

ACCESS_DENIED = {
    403: {"description": "Access denied. A restricted network returns contest_ip_not_allowed."}
}


@router.get("/contests", response_model=tuple[ContestSchedule, ...])
async def contests(
    schedules: Schedules, status: Literal["upcoming", "running", "ended"] | None = None
):
    return await schedules.list(status)


@router.get("/contest-schedules", response_model=ContestSchedulePage)
async def contest_schedules(
    schedules: Schedules,
    response: Response,
    status: Literal["upcoming", "running", "ended", "active"] | None = None,
    search: Annotated[str | None, Query(max_length=120)] = None,
    format: ContestFormat | None = None,
    mode: ParticipationMode | None = None,
    rated: bool | None = None,
    page: Annotated[int, Query(ge=1, le=1000000)] = 1,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
):
    response.headers["Cache-Control"] = "no-store"
    return await schedules.page(
        status=status,
        search=search.strip() if search else None,
        format=format,
        mode=mode,
        rated=rated,
        page=page,
        limit=limit,
    )


@router.get("/contests/agent-access", response_model=ContestAgentAccess)
async def learning_agent_access(
    response: Response,
    principal: Reader,
    schedules: Schedules,
    feature: Literal["agent", "discussion"] = "agent",
):
    response.headers["Cache-Control"] = "no-store"
    async with schedules.sessions() as db:
        return await agent_access(db, principal.account_id, discussion=feature == "discussion")


@router.get("/contests/{key}", response_model=ContestSchedule)
async def schedule(key: str, schedules: Schedules):
    try:
        return await schedules.detail(key)
    except ScheduleUnavailable:
        raise HTTPException(404, "contest unavailable") from None


@router.post("/admin/contest-schedules", response_model=ContestSchedule, status_code=201)
async def publish(body: PublishContest, principal: Writer, schedules: Schedules):
    try:
        return await schedules.publish(principal, body)
    except AdministrationDenied:
        raise HTTPException(403, "contest scheduling requires administrator access") from None
    except AuthenticationFailed:
        raise HTTPException(401, "authentication required") from None
    except ScheduleConflict as error:
        raise HTTPException(409, str(error)) from None
    except SecretCipherUnavailable:
        raise HTTPException(503, "contest_password_key_unavailable") from None


async def editor_policy_result(schedules, principal, key, body=None):
    try:
        return await schedules.editor_policy(principal, key, body)
    except AdministrationDenied:
        raise HTTPException(403, "contest scheduling requires administrator access") from None
    except AuthenticationFailed:
        raise HTTPException(401, "authentication required") from None
    except ScheduleUnavailable:
        raise HTTPException(404, "contest unavailable") from None
    except ScheduleConflict as error:
        raise HTTPException(409, str(error)) from None
    except SecretCipherUnavailable:
        raise HTTPException(503, "contest_password_key_unavailable") from None


@router.get("/admin/contest-schedules/{key}/editor-policy", response_model=ContestPolicyDetail)
async def read_editor_policy(key: str, principal: Reader, schedules: Schedules):
    return await editor_policy_result(schedules, principal, key)


@router.put("/admin/contest-schedules/{key}/editor-policy", response_model=ContestEditorPolicy)
async def save_editor_policy(
    key: str, body: UpdateContestEditorPolicy, principal: Writer, schedules: Schedules
):
    return await editor_policy_result(schedules, principal, key, body)


@router.get(
    "/contests/{key}/editor-problems",
    response_model=tuple[ContestEditorProblem, ...],
    responses=ACCESS_DENIED,
)
async def editor_problems(
    key: str, response: Response, principal: Reader, schedules: Schedules, client_ip: ClientIP
):
    response.headers["Cache-Control"] = "no-store"
    try:
        return await schedules.editor_problems(principal, key, client_ip)
    except ContestAccessDenied as error:
        raise HTTPException(403, str(error)) from None
    except AuthenticationFailed:
        raise HTTPException(401, "authentication required") from None


@router.get(
    "/contests/{key}/problems/{version_id}",
    response_model=ProblemDetail,
    responses={**ACCESS_DENIED, 404: {"description": "Contest or problem version unavailable."}},
)
async def contest_problem(
    key: str,
    version_id: UUID,
    request: Request,
    response: Response,
    principal: Reader,
    schedules: Schedules,
    client_ip: ClientIP,
) -> ProblemDetail:
    response.headers["Cache-Control"] = "private, no-store"
    try:
        detail = await schedules.problem_detail(principal, key, version_id, client_ip)
        return with_execution_availability(request, detail)
    except ContestAccessDenied as error:
        raise HTTPException(403, str(error)) from None
    except AuthenticationFailed:
        raise HTTPException(401, "authentication required") from None
    except (ScheduleUnavailable, ProblemUnavailable):
        raise HTTPException(404, "contest problem unavailable") from None


@router.get(
    "/contests/{key}/problems/{version_id}/images/{digest}",
    response_class=Response,
    responses=IMAGE_RESPONSE,
)
async def contest_statement_image(
    key: str,
    version_id: UUID,
    digest: ImageDigest,
    principal: Reader,
    schedules: Schedules,
    client_ip: ClientIP,
):
    try:
        return image_response(
            await schedules.problem_detail(
                principal, key, version_id, client_ip, image_digest=digest
            )
        )
    except ContestAccessDenied as error:
        raise HTTPException(403, str(error)) from None
    except AuthenticationFailed:
        raise HTTPException(401, "authentication required") from None
    except (ScheduleUnavailable, ProblemUnavailable):
        raise HTTPException(404, "statement image unavailable") from None


async def registration_result[T](response: Response, operation: Awaitable[T]) -> T:
    response.headers["Cache-Control"] = "no-store"
    try:
        return await operation
    except ContestAccessDenied as error:
        raise HTTPException(403, str(error)) from None
    except AuthenticationFailed:
        raise HTTPException(401, "authentication required") from None
    except ScheduleUnavailable:
        raise HTTPException(404, "contest unavailable") from None
    except ScheduleConflict as error:
        raise HTTPException(409, str(error)) from None
    except AdministrationDenied:
        raise HTTPException(403, "administrator required") from None
    except InvalidRegistrationCaptcha:
        raise HTTPException(422, "contest_registration_captcha_invalid") from None
    except SecretCipherUnavailable:
        raise HTTPException(503, "contest_password_key_unavailable") from None


@router.get("/contests/{key}/registration", response_model=ContestRegistration)
async def registration(key: str, response: Response, principal: Reader, schedules: Schedules):
    return await registration_result(response, schedules.registration(principal, key))


@router.post(
    "/contests/{key}/registration-captcha",
    response_model=ContestRegistrationCaptcha,
    responses={
        200: {"headers": {"Cache-Control": {"schema": {"type": "string", "const": "no-store"}}}},
        **ACCESS_DENIED,
        409: {"description": "Registration is closed."},
    },
)
async def registration_captcha(
    key: str, response: Response, principal: Writer, schedules: Schedules, client_ip: ClientIP
):
    return await registration_result(
        response, schedules.issue_registration_captcha(principal, key, client_ip)
    )


@router.put(
    "/contests/{key}/registration",
    response_model=ContestRegistration,
    responses={
        **ACCESS_DENIED,
        409: {"description": "Registration is closed."},
        422: {"description": "Invalid request or incorrect, expired, or used CAPTCHA."},
    },
)
async def confirm(
    key: str,
    response: Response,
    principal: Writer,
    schedules: Schedules,
    client_ip: ClientIP,
    body: ConfirmContestRegistration,
):
    return await registration_result(
        response, schedules.confirm_registration(principal, key, client_ip, body)
    )


@router.delete(
    "/contests/{key}/registration",
    response_model=ContestRegistration,
    responses={
        403: {"description": "A regular account is required. Contest accounts cannot cancel."},
        409: {"description": "The contest has already started."},
    },
)
async def cancel_registration(
    key: str, response: Response, principal: Writer, schedules: Schedules
):
    return await registration_result(response, schedules.cancel_registration(principal, key))


@router.get("/contests/{key}/registrations", response_model=ContestRegistrations)
async def registrations(
    key: str,
    response: Response,
    schedules: Schedules,
    offset: Annotated[int, Query(ge=0, le=2_147_483_647)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
):
    response.headers["Cache-Control"] = "no-store"
    try:
        return await schedules.registrations(key, offset, limit)
    except ScheduleUnavailable:
        raise HTTPException(404, "contest unavailable") from None


@router.post(
    "/admin/contests/{key}/temp-accounts", response_model=ContestAccountBatch, status_code=201
)
async def generate_temp_accounts(
    key: str, body: GenerateContestAccounts, principal: Writer, schedules: Schedules
):
    if not principal.is_administrator:
        raise HTTPException(403, "administrator required")
    try:
        return await schedules.generate_temp_accounts(principal, key, body)
    except AdministrationDenied:
        raise HTTPException(403, "administrator required") from None
    except ScheduleUnavailable:
        raise HTTPException(404, "contest unavailable") from None
    except ScheduleConflict as error:
        raise HTTPException(409, str(error)) from None
    except UsernameTaken:
        raise HTTPException(409, "contest_account_username_taken") from None
    except DefaultPasswordUnavailable:
        raise HTTPException(409, "default password is not configured") from None
    except SecretCipherUnavailable:
        raise HTTPException(503, "batch password key unavailable") from None
    except LoginThrottled:
        raise HTTPException(429, "account creation temporarily busy") from None


@router.post("/admin/contests/{key}/temp-accounts/disable", response_model=DisabledContestAccounts)
async def disable_temp_accounts(key: str, principal: Writer, schedules: Schedules):
    if not principal.is_administrator:
        raise HTTPException(403, "administrator required")
    try:
        return await schedules.disable_temp_accounts(principal, key)
    except AdministrationDenied:
        raise HTTPException(403, "administrator required") from None
    except ScheduleUnavailable:
        raise HTTPException(404, "contest unavailable") from None


@router.get("/contests/{key}/standings", response_model=ContestStandings, responses=ACCESS_DENIED)
async def standings(
    key: str,
    response: Response,
    request: Request,
    schedules: Schedules,
    client_ip: ClientIP,
    live: Annotated[
        bool, Query(description="Reveal the real-time board (administrator only).")
    ] = False,
):
    response.headers["Cache-Control"] = "no-store"
    try:
        return await schedules.standings(
            key, lambda: optional_principal(request), client_ip, live=live
        )
    except ContestAccessDenied as error:
        raise HTTPException(403, str(error)) from None
    except ScheduleUnavailable:
        raise HTTPException(404, "contest unavailable") from None


@router.get(
    "/contests/{key}/resolver",
    response_model=ContestResolver,
    responses={**ACCESS_DENIED, 409: {"description": "Contest must be ended and frozen."}},
)
async def resolver(
    key: str,
    response: Response,
    principal: Visitor,
    schedules: Schedules,
    client_ip: ClientIP,
):
    response.headers["Cache-Control"] = "no-store"
    try:
        return await schedules.resolver(key, principal, client_ip)
    except ContestAccessDenied as error:
        raise HTTPException(403, str(error)) from None
    except ScheduleUnavailable:
        raise HTTPException(404, "contest unavailable") from None
    except ScheduleConflict as error:
        raise HTTPException(409, str(error)) from None


@router.post(
    "/contests/{key}/unfreeze",
    response_model=ContestUnfreeze,
    responses={
        403: {"description": "Administrator required."},
        409: {"description": "Contest is not frozen."},
    },
)
async def unfreeze(key: str, response: Response, principal: Writer, schedules: Schedules):
    response.headers["Cache-Control"] = "no-store"
    try:
        return await schedules.unfreeze(principal, key)
    except AdministrationDenied:
        raise HTTPException(403, "administrator required") from None
    except AuthenticationFailed:
        raise HTTPException(401, "authentication required") from None
    except ScheduleUnavailable:
        raise HTTPException(404, "contest unavailable") from None
    except ScheduleConflict as error:
        raise HTTPException(409, str(error)) from None


@router.get(
    "/contests/{key}/submissions",
    response_model=ContestSubmissionPage,
    responses=ACCESS_DENIED,
)
async def submissions(
    key: str,
    response: Response,
    principal: Reader,
    schedules: Schedules,
    client_ip: ClientIP,
    after: Annotated[str | None, Query(max_length=128)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
):
    response.headers["Cache-Control"] = "no-store"
    try:
        return await schedules.submissions(principal, key, client_ip, after, limit)
    except ContestAccessDenied as error:
        raise HTTPException(403, str(error)) from None
    except ScheduleUnavailable:
        raise HTTPException(404, "contest unavailable") from None
    except ValueError as error:
        raise HTTPException(422, str(error)) from None


@router.get("/contests/{key}/messages", response_model=ContestInbox)
async def contest_inbox(
    key: str,
    response: Response,
    principal: Reader,
    schedules: Schedules,
    client_ip: ClientIP,
    summary: bool = False,
    page: Annotated[int, Query(ge=0, le=100000)] = 0,
    version_id: UUID | None = None,
    status: Literal["announcements", "answered", "pending", "unread"] | None = None,
    author: Annotated[str | None, Query(max_length=80)] = None,
    since: AwareDatetime | None = None,
):
    return await registration_result(
        response,
        messages.inbox(
            schedules,
            principal,
            key,
            client_ip,
            summary=summary,
            page=page,
            version_id=version_id,
            status=status,
            author=author,
            since=since,
        ),
    )


@router.post("/contests/{key}/messages/read", status_code=204)
async def read_messages(
    key: str,
    response: Response,
    principal: Writer,
    schedules: Schedules,
    client_ip: ClientIP,
    body: Annotated[list[ContestMessageRef], Body(min_length=1, max_length=messages.PAGE_SIZE)],
):
    await registration_result(
        response, messages.mark_read(schedules, principal, key, client_ip, body)
    )


@router.post("/contests/{key}/clarifications", status_code=201, response_model=UUID)
async def ask(
    key: str,
    response: Response,
    principal: Writer,
    schedules: Schedules,
    client_ip: ClientIP,
    body: ContestQuestion,
):
    return await registration_result(
        response, messages.post_message(schedules, principal, key, client_ip, body)
    )


@router.post("/admin/contests/{key}/announcements", response_model=UUID)
async def announce(
    key: str,
    response: Response,
    principal: Writer,
    schedules: Schedules,
    client_ip: ClientIP,
    body: ContestAnnouncement,
):
    return await registration_result(
        response, messages.post_message(schedules, principal, key, client_ip, body)
    )


@router.post("/admin/contests/{key}/clarifications/{message_id}/reply", response_model=UUID)
async def answer(
    key: str,
    message_id: UUID,
    response: Response,
    principal: Writer,
    schedules: Schedules,
    client_ip: ClientIP,
    body: ContestReply,
):
    return await registration_result(
        response,
        messages.post_message(schedules, principal, key, client_ip, body, reply_to=message_id),
    )
