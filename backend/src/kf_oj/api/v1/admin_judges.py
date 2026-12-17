from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.exc import SQLAlchemyError

from kf_oj.api.dependencies import current_principal, unsafe_principal
from kf_oj.contracts.judge_control import (
    NodePolicy,
    NodePulse,
    NodeRegister,
    NodeRegistered,
    PulseReply,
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
    EnrollmentTicket,
    IssueEnrollment,
    ResetCircuit,
    ShadowCluster,
    UpdateNodePolicy,
    UpdateStrategy,
)
from kf_oj.contracts.judge_status import JudgeStatus
from kf_oj.contracts.judging import decode_wire
from kf_oj.contracts.judging_v2 import AdmissionRegistry
from kf_oj.infra.coordinator import JudgeStatusUnavailable
from kf_oj.modules.identity.public import Principal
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
    async with _sessions(request)() as session:
        return await cluster.create_node(session, body)


async def _change(request: Request, node_id: UUID, action: str):
    async with _sessions(request)() as session:
        try:
            return await cluster.change_node(session, node_id, action)
        except cluster.NodeRejected:
            raise HTTPException(404, "judge node not found") from None
        except cluster.NodeConflict:
            raise HTTPException(409, "judge node state conflict") from None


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
    return await _change(request, node_id, body.action)


@router.delete("/judge-nodes/{node_id}", status_code=204)
async def delete_judge_node(
    request: Request, node_id: UUID, principal: Annotated[Principal, Depends(unsafe_principal)]
):
    _administrator(principal)
    await _change(request, node_id, "delete")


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
    except cluster.UnauthorizedConfiguration:
        raise HTTPException(422, "unauthorized node configuration") from None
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
        return await cluster.issue_enrollment(db, principal.account_id, body)


@router.delete("/judge-node-enrollments/{enrollment_id}", status_code=204)
async def revoke_enrollment(
    request: Request,
    enrollment_id: UUID,
    principal: Annotated[Principal, Depends(unsafe_principal)],
):
    _administrator(principal)
    async with _registry(request) as db:
        await cluster.revoke_enrollment(db, principal.account_id, enrollment_id)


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
        return await cluster.update_node_policy(db, principal.account_id, node_id, body)


@router.patch("/judge-router/strategy", status_code=204)
async def update_router_strategy(
    request: Request,
    body: UpdateStrategy,
    principal: Annotated[Principal, Depends(unsafe_principal)],
):
    _administrator(principal)
    async with _registry(request) as db:
        await cluster.update_strategy(db, principal.account_id, body)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.post("/judge-nodes/{node_id}/reset-circuit", status_code=204)
async def reset_circuit(
    request: Request,
    node_id: UUID,
    body: ResetCircuit,
    principal: Annotated[Principal, Depends(unsafe_principal)],
):
    _administrator(principal)
    control = request.app.state.coordinator
    if not control:
        raise HTTPException(503, "coordinator unavailable")
    async with _registry(request) as db:
        command = await cluster.prepare_reset(db, principal.account_id, node_id, body)
    try:
        if not await control.reset_circuit(command):
            raise HTTPException(409, "circuit state conflict")
    except JudgeStatusUnavailable:
        raise HTTPException(503, "coordinator unavailable") from None
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.get("/judge-nodes/v2", response_model=ShadowCluster)
async def shadow_cluster(
    request: Request, principal: Annotated[Principal, Depends(current_principal)]
):
    _administrator(principal)
    async with _registry(request) as db:
        return await cluster.shadow_cluster(db)


@router.get("/judge-nodes/{node_id}/snapshot", response_model=ShadowCluster)
async def node_snapshot(
    request: Request, node_id: UUID, principal: Annotated[Principal, Depends(current_principal)]
):
    _administrator(principal)
    async with _registry(request) as db:
        result = await cluster.shadow_cluster(db, node_id)
        if not result.nodes:
            raise HTTPException(404, "judge node not found")
        return result


async def _wire(request, body, credentials):
    if not credentials:
        raise HTTPException(401, "judge node credential required")
    try:
        # FastAPI has already parsed the model. Reject duplicate keys and oversized wire bodies too.
        decode_wire(type(body), await request.body())
    except ValueError:
        raise HTTPException(422, "invalid control message") from None
    return credentials.credentials


@worker_router.post(
    "/register", response_model=NodeRegistered, responses={201: {"model": NodeRegistered}}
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
        result, created = await cluster.register_node(db, token, body)
        response.status_code = 201 if created else 200
        return result


@worker_router.post("/{node_id}/heartbeat-v2", response_model=PulseReply)
async def judge_node_pulse(
    request: Request,
    node_id: UUID,
    body: NodePulse,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Security(node_bearer)],
):
    token = await _wire(request, body, credentials)
    async with _registry(request) as db:
        return await cluster.record_pulse(db, node_id, token, body)
