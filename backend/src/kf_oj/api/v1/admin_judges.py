import asyncio
from contextlib import asynccontextmanager, suppress
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, Security
from fastapi.exceptions import RequestValidationError
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.exc import SQLAlchemyError

from kf_oj.api.dependencies import current_principal, unsafe_principal
from kf_oj.contracts.judge_control import (
    ControlPoll,
    NodeCommand,
    NodePolicy,
    NodePulse,
    NodeReceipt,
    NodeRegister,
    NodeRegistered,
    PulseReply,
    RegistrationExpired,
    RegistrationRetryMismatch,
)
from kf_oj.contracts.judge_nodes import (
    CreateJudgeNode,
    JudgeClusterView,
    JudgeNodeAction,
    JudgeNodeToken,
    NodeHeartbeat,
    NodeHeartbeatReply,
)
from kf_oj.contracts.judge_registry import (
    AuditEntry,
    CommandView,
    EnrollmentTicket,
    IssueEnrollment,
    NodeSnapshot,
    RequestCommand,
    ResetCircuit,
    ShadowCluster,
    UpdateNodePolicy,
    UpdateStrategy,
)
from kf_oj.contracts.judge_status import JudgeStatus
from kf_oj.contracts.judging import decode_wire
from kf_oj.contracts.judging_v2 import AdmissionRegistry
from kf_oj.infra.coordinator import JudgeStatusUnavailable
from kf_oj.modules.identity.public import AdministrationDenied, Principal
from kf_oj.modules.submissions import public as cluster

router = APIRouter(prefix="/admin", tags=["admin-judges"])
worker_router = APIRouter(prefix="/internal/judge-nodes", tags=["judge node heartbeat"])
node_bearer = HTTPBearer(auto_error=False, scheme_name="JudgeNodeToken")


@router.get("/judge-status", response_model=JudgeStatus)
async def admin_judge_status(
    request: Request, principal: Annotated[Principal, Depends(current_principal)]
):
    if not principal.is_administrator:
        raise HTTPException(403, "administrator required")
    coordinator = getattr(request.app.state, "coordinator", None)
    if coordinator is None:
        raise HTTPException(503, "judge_status_not_configured")
    try:
        return await coordinator.judge_status()
    except JudgeStatusUnavailable as exc:
        reason = str(exc)
        if reason == "judge_status_timeout":
            status = 504
        elif reason in {
            "judge_status_unreachable",
            "judge_status_busy",
            "judge_status_dependency_unavailable",
        }:
            status = 503
        else:
            status = 502
        raise HTTPException(status, reason) from None


def _administrator(principal: Principal):
    if not principal.is_administrator:
        raise HTTPException(403, "administrator required")


def _admin(request: Request, principal: Principal):
    return cluster.NodeAdministrator(request.app.state.identity, principal)


def _sessions(request: Request):
    sessions = getattr(request.app.state, "sessions", None)
    if sessions is None:
        raise HTTPException(503, "judge registry unavailable")
    return sessions


@router.get("/judge-nodes", response_model=JudgeClusterView)
async def judge_nodes(
    request: Request,
    response: Response,
    principal: Annotated[Principal, Depends(current_principal)],
):
    _administrator(principal)
    response.headers["Cache-Control"] = "no-store"
    async with _sessions(request)() as session:
        admission = request.app.state.settings.judge_admission
        if isinstance(admission, AdmissionRegistry):
            admission = admission.legacy or admission.multi_runtime
        return await cluster.cluster_view(
            session, slot_limit=admission.max_concurrent_jobs if admission else None
        )


@router.post("/judge-nodes", response_model=JudgeNodeToken, status_code=201)
async def create_judge_node(
    request: Request,
    response: Response,
    body: CreateJudgeNode,
    principal: Annotated[Principal, Depends(unsafe_principal)],
):
    _administrator(principal)
    response.headers["Cache-Control"] = "no-store"
    key = uuid4()
    response.headers["X-Request-ID"] = str(key)
    async with _registry(request) as session:
        return await cluster.create_node(session, _admin(request, principal), body, key)


async def _change(
    request: Request, response: Response, principal: Principal, node_id: UUID, action: str
):
    key = uuid4()
    response.headers["X-Request-ID"] = str(key)
    async with _registry(request) as session:
        try:
            return await cluster.change_node(
                session, _admin(request, principal), node_id, action, key
            )
        except cluster.NodeRejected:
            raise HTTPException(404, "judge node not found") from None
        except cluster.NodeConflict as exc:
            if exc.pending_cleanup:
                raise HTTPException(
                    409, {"code": "cleanup_pending", "pending_cleanup": exc.pending_cleanup}
                ) from None
            raise


@router.post("/judge-nodes/{node_id}/actions", response_model=JudgeNodeToken | None)
async def change_judge_node(
    request: Request,
    response: Response,
    node_id: UUID,
    body: JudgeNodeAction,
    principal: Annotated[Principal, Depends(unsafe_principal)],
):
    _administrator(principal)
    response.headers["Cache-Control"] = "no-store"
    return await _change(request, response, principal, node_id, body.action)


@router.delete("/judge-nodes/{node_id}", status_code=204)
async def delete_judge_node(
    request: Request,
    response: Response,
    node_id: UUID,
    principal: Annotated[Principal, Depends(unsafe_principal)],
):
    _administrator(principal)
    await _change(request, response, principal, node_id, "delete")


@worker_router.post("/{node_id}/heartbeat", response_model=NodeHeartbeatReply)
async def judge_node_heartbeat(
    request: Request,
    response: Response,
    node_id: UUID,
    body: NodeHeartbeat,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Security(node_bearer)],
):
    if credentials is None:
        raise HTTPException(401, "judge node credential required")
    async with _sessions(request)() as session:
        try:
            result = await cluster.record_heartbeat(session, node_id, credentials.credentials, body)
        except cluster.NodeRejected:
            raise HTTPException(401, "judge node credential rejected") from None
        except cluster.NodeConflict:
            raise HTTPException(409, "session heartbeat required") from None
    if (redis := getattr(request.app.state, "redis", None)) is not None:
        await redis.judge_heartbeat(node_id, body.model_dump_json(), ttl=cluster.HEARTBEAT_TTL)
    response.headers["Cache-Control"] = "no-store"
    return result


@asynccontextmanager
async def _registry(request: Request):
    try:
        async with _sessions(request)() as db:
            yield db
    except cluster.NodeRejected:
        raise HTTPException(401, "judge node credential rejected") from None
    except cluster.NodeConflict:
        raise HTTPException(409, "judge node state conflict") from None
    except AdministrationDenied:
        raise HTTPException(403, "administrator required") from None
    except cluster.UnauthorizedConfiguration as exc:
        raise HTTPException(422, str(exc) or "unauthorized node configuration") from None
    except (SQLAlchemyError, OSError, TimeoutError):
        raise HTTPException(503, "judge registry unavailable") from None


@router.post("/judge-node-enrollments", response_model=EnrollmentTicket, status_code=201)
async def issue_enrollment(
    request: Request,
    body: IssueEnrollment,
    principal: Annotated[Principal, Depends(unsafe_principal)],
):
    _administrator(principal)
    async with _registry(request) as db:
        return await cluster.issue_enrollment(
            db, _admin(request, principal), body, request.app.state.settings.judge_admission
        )


@router.delete("/judge-node-enrollments/{enrollment_id}", status_code=204)
async def revoke_enrollment(
    request: Request,
    enrollment_id: UUID,
    principal: Annotated[Principal, Depends(unsafe_principal)],
):
    _administrator(principal)
    async with _registry(request) as db:
        await cluster.revoke_enrollment(db, _admin(request, principal), enrollment_id)


@router.patch("/judge-nodes/{node_id}/policy", response_model=NodePolicy)
async def update_node_policy(
    request: Request,
    response: Response,
    node_id: UUID,
    body: UpdateNodePolicy,
    principal: Annotated[Principal, Depends(unsafe_principal)],
):
    _administrator(principal)
    response.headers["Cache-Control"] = "no-store"
    async with _registry(request) as db:
        return await cluster.update_node_policy(db, _admin(request, principal), node_id, body)


@router.patch("/judge-router/strategy", status_code=204)
async def update_router_strategy(
    request: Request,
    body: UpdateStrategy,
    principal: Annotated[Principal, Depends(unsafe_principal)],
):
    _administrator(principal)
    async with _registry(request) as db:
        await cluster.update_strategy(db, _admin(request, principal), body)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.post("/judge-nodes/{node_id}/reset-circuit", status_code=204)
async def reset_circuit(
    request: Request,
    node_id: UUID,
    body: ResetCircuit,
    principal: Annotated[Principal, Depends(unsafe_principal)],
):
    _administrator(principal)
    async with _registry(request) as db:
        command = await cluster.prepare_reset(db, _admin(request, principal), node_id, body)
    await _operate(request, command)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.get("/judge-nodes/v2", response_model=ShadowCluster)
async def shadow_cluster(
    request: Request,
    response: Response,
    principal: Annotated[Principal, Depends(current_principal)],
):
    _administrator(principal)
    response.headers["Cache-Control"] = "no-store"
    async with _registry(request) as db:
        return await cluster.shadow_cluster(db)


async def _operate(request, command):
    accepted = None
    try:
        control = getattr(request.app.state, "coordinator", None)
        if not control:
            raise HTTPException(503, "coordinator unavailable")
        accepted = await control.node_command(command)
    except JudgeStatusUnavailable:
        raise HTTPException(503, "coordinator unavailable") from None
    finally:
        async with _registry(request) as db:
            await cluster.commands.coordinator_result(db, command.node_id, command, accepted)
    if not accepted:
        raise HTTPException(409, "command target changed")


@router.get("/judge-nodes/{node_id}/snapshot", response_model=NodeSnapshot)
async def node_snapshot(
    request: Request,
    response: Response,
    node_id: UUID,
    principal: Annotated[Principal, Depends(current_principal)],
    fault_offset: Annotated[int, Query(ge=0, le=10000)] = 0,
):
    _administrator(principal)
    response.headers["Cache-Control"] = "no-store"
    async with _registry(request) as db:
        return await cluster.commands.node_snapshot(db, node_id, fault_offset)


@router.get("/judge-nodes/{node_id}/audit", response_model=list[AuditEntry])
async def node_audit(
    request: Request,
    response: Response,
    node_id: UUID,
    principal: Annotated[Principal, Depends(current_principal)],
    request_id: UUID | None = None,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
):
    _administrator(principal)
    response.headers["Cache-Control"] = "no-store"
    async with _registry(request) as db:
        return await cluster.commands.audit_log(db, node_id, request_id, offset)


async def _command_actor(
    request: Request, node_id: UUID, principal: Annotated[Principal, Depends(unsafe_principal)]
):
    _administrator(principal)
    try:
        yield principal
    except RequestValidationError as exc:
        # Never echo or persist unknown actions, fields or arbitrary input.
        async with _registry(request) as db:
            key = None
            if isinstance(exc.body, dict):
                with suppress(ValueError):
                    key = UUID(str(exc.body.get("request_id")))
            await cluster.commands.invalid_command(db, node_id, _admin(request, principal), key)
        raise HTTPException(422, "invalid node command") from None


@router.post("/judge-nodes/{node_id}/commands", response_model=CommandView, status_code=202)
async def issue_command(
    request: Request,
    response: Response,
    node_id: UUID,
    body: RequestCommand,
    principal: Annotated[Principal, Depends(_command_actor)],
):
    response.headers["Cache-Control"] = "no-store"
    async with _registry(request) as db:
        try:
            decode_wire(RequestCommand, await request.body(), max_bytes=4096)
        except ValueError:
            await cluster.commands.invalid_command(
                db, node_id, _admin(request, principal), body.request_id
            )
            raise HTTPException(422, "invalid node command") from None
        row, created = await cluster.commands.issue_command(
            db, _admin(request, principal), node_id, body
        )
    # Acceptance commits the authorization decision. Later revocation blocks
    # new submissions and replays, not the completion of an accepted operation.
    if body.action == "force_cleanup" and row.status == "accepted":
        await _operate(request, NodeCommand.model_validate(row.command))
    if not created:
        response.status_code = 200
    return await command_view(request, response, node_id, body.request_id, principal)


@router.get("/judge-nodes/{node_id}/commands/{command_id}", response_model=CommandView)
async def command_view(
    request: Request,
    response: Response,
    node_id: UUID,
    command_id: UUID,
    principal: Annotated[Principal, Depends(current_principal)],
):
    _administrator(principal)
    response.headers["Cache-Control"] = "no-store"
    async with _registry(request) as db:
        _, rows = await cluster.commands.command_views(db, node_id, command_id)
        if not rows:
            raise HTTPException(404, "command not found")
        return rows[0]


async def _wire(request, body, credentials):
    if not credentials:
        raise HTTPException(401, "judge node credential required")
    try:
        # FastAPI has already parsed the model. Reject duplicate keys and oversized wire bodies too.
        decode_wire(
            type(body),
            await request.body(),
            max_bytes=4096 if isinstance(body, (ControlPoll, NodeReceipt)) else 256 * 1024,
        )
    except ValueError:
        raise HTTPException(422, "invalid control message") from None
    return credentials.credentials


@worker_router.post(
    "/register",
    response_model=NodeRegistered,
    responses={
        201: {"model": NodeRegistered},
        410: {"model": RegistrationExpired},
        412: {"model": RegistrationRetryMismatch},
    },
)
async def register_node(
    request: Request,
    response: Response,
    body: NodeRegister,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Security(node_bearer)],
):
    token = await _wire(request, body, credentials)
    async with _registry(request) as db:
        await request.app.state.redis.require_budget(
            "judge-register", str(body.worker_id), limit=10, seconds=60
        )
        result, created = await cluster.register_node(
            db, token, body, request.app.state.settings.judge_admission
        )
        if isinstance(result, RegistrationExpired | RegistrationRetryMismatch):
            return Response(
                result.model_dump_json(),
                status_code=410 if isinstance(result, RegistrationExpired) else 412,
                media_type="application/json",
                headers={"Cache-Control": "no-store"},
            )
        response.status_code = 201 if created else 200
        return result


@worker_router.post("/{node_id}/heartbeat-v2", response_model=PulseReply)
async def judge_node_pulse(
    request: Request,
    node_id: UUID,
    response: Response,
    body: NodePulse,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Security(node_bearer)],
):
    token = await _wire(request, body, credentials)
    async with _registry(request) as db:
        response.headers["Cache-Control"] = "no-store"
        return await cluster.record_pulse(
            db, node_id, token, body, request.app.state.settings.judge_admission
        )


@worker_router.post(
    "/{node_id}/control/poll",
    response_model=NodeCommand,
    responses={204: {"description": "No pending command"}},
)
async def control_poll(
    request: Request,
    response: Response,
    node_id: UUID,
    body: ControlPoll,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Security(node_bearer)],
):
    token = await _wire(request, body, credentials)
    response.headers["Cache-Control"] = "no-store"
    key = uuid4()
    clock = asyncio.get_running_loop().time
    deadline = clock() + body.wait_ms / 1000
    first = True
    while True:
        last = clock() >= deadline
        async with _registry(request) as db:
            result = await cluster.commands.poll_command(db, node_id, token, body, key, first, last)
        if result:
            return result
        if last or await request.is_disconnected():
            return Response(status_code=204, headers={"Cache-Control": "no-store"})
        first = False
        await asyncio.sleep(min(0.5, max(0, deadline - clock())))


@worker_router.post("/{node_id}/control/receipts", status_code=204)
async def control_receipt(
    request: Request,
    node_id: UUID,
    body: NodeReceipt,
    instance: Annotated[UUID, Header(alias="X-Judge-Instance-ID")],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Security(node_bearer)],
):
    token = await _wire(request, body, credentials)
    async with _registry(request) as db:
        await cluster.commands.record_receipt(db, node_id, token, instance, body)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
