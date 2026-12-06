from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from kf_oj.api.dependencies import current_principal, unsafe_principal
from kf_oj.contracts.judge_nodes import (
    CreateJudgeNode,
    JudgeClusterView,
    JudgeNodeAction,
    JudgeNodeToken,
    NodeHeartbeat,
    NodeHeartbeatReply,
)
from kf_oj.contracts.judge_status import JudgeStatus
from kf_oj.contracts.judging_v2 import AdmissionRegistry
from kf_oj.infra.coordinator import JudgeStatusUnavailable
from kf_oj.modules.identity.public import Principal
from kf_oj.modules.submissions import cluster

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
    if (redis := getattr(request.app.state, "redis", None)) is not None:
        await redis.judge_heartbeat(node_id, body.model_dump_json(), ttl=cluster.HEARTBEAT_TTL)
    response.headers["Cache-Control"] = "no-store"
    return result
