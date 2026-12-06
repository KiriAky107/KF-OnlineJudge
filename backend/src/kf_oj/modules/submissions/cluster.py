"""Operations for the judge node registry. Coordinator owns evaluation transitions."""

import hashlib
import hmac
import re
import secrets
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import case, func, select

from kf_oj.contracts.judge_nodes import (
    CreateJudgeNode,
    JudgeClusterView,
    JudgeNodeToken,
    JudgeNodeView,
    JudgeQueueDepth,
    NodeHeartbeat,
    NodeHeartbeatReply,
)
from kf_oj.modules.submissions.models import Evaluation, JudgeAttempt, JudgeNode, Submission

ACTIVE = ("claimed", "compiling", "running", "cancelling")
HEARTBEAT_TTL = 15


class NodeRejected(Exception):
    pass


class NodeConflict(Exception):
    pass


def token_digest(token: str | None) -> str | None:
    if token is not None and re.fullmatch(r"[0-9a-f]{64}", token):
        return hashlib.sha256(token.encode("ascii")).hexdigest()
    return None


def _issue(node):
    token = secrets.token_hex(32)
    node.token_hash = token_digest(token)
    return JudgeNodeToken(node_id=node.node_id, node_token=token)


async def _locked(session, node_id):
    return await session.scalar(
        select(JudgeNode)
        .where(JudgeNode.node_id == node_id, JudgeNode.deleted_at.is_(None))
        .with_for_update()
    )


def _fresh(node, now):
    return node.last_heartbeat_at is not None and now - node.last_heartbeat_at < timedelta(
        seconds=HEARTBEAT_TTL
    )


def _status(node, now):
    return "offline" if node.status != "disabled" and not _fresh(node, now) else node.status


async def create_node(session, body: CreateJudgeNode):
    node = JudgeNode(node_id=uuid4(), **body.model_dump())
    result = _issue(node)
    session.add(node)
    await session.commit()
    return result


async def change_node(session, node_id: UUID, action: str):
    node = await _locked(session, node_id)
    if node is None:
        raise NodeRejected
    now = await session.scalar(select(func.clock_timestamp()))
    result = None
    if action == "rotate":
        result = _issue(node)
        node.last_heartbeat_at = None
        node.active_jobs = 0
        if node.status != "disabled":
            node.status = "offline"
    elif action == "disable":
        node.status = "disabled"
    elif action == "enable":
        node.drain_requested = False
        node.status = "online" if _fresh(node, now) else "offline"
    elif action == "drain":
        if _status(node, now) not in ("online", "draining"):
            raise NodeConflict
        node.drain_requested = True
        node.status = "draining"
    elif action == "delete":
        active = await session.scalar(
            select(func.count())
            .select_from(Evaluation)
            .join(JudgeAttempt, JudgeAttempt.id == Evaluation.current_attempt_id)
            .where(JudgeAttempt.node_id == node_id, Evaluation.state.in_(ACTIVE))
        )
        if _status(node, now) != "offline" or active:
            raise NodeConflict
        # Preserve foreign keys on historical attempts while revoking the identity.
        node.status = "offline"
        node.deleted_at = now
        node.token_hash = secrets.token_hex(32)
    else:
        raise ValueError("unknown node action")
    node.updated_at = now
    await session.commit()
    return result


async def record_heartbeat(session, node_id: UUID, token: str, body: NodeHeartbeat):
    digest = token_digest(token)
    if digest is None:
        raise NodeRejected
    node = await _locked(session, node_id)
    if node is None or not hmac.compare_digest(node.token_hash, digest):
        raise NodeRejected
    if node.status != "disabled":
        node.status = "draining" if node.drain_requested or body.draining else "online"
    node.last_heartbeat_at = node.updated_at = await session.scalar(select(func.clock_timestamp()))
    node.active_jobs = min(body.active_jobs, node.max_concurrency)
    node.cpu_usage_pct = body.cpu_usage_pct
    node.memory_used_mb = body.memory_used_mb
    node.memory_total_mb = body.memory_total_mb
    node.supported_languages = list(dict.fromkeys(body.supported_languages))
    node.supports_spj = body.supports_spj
    node.supports_interactive = body.supports_interactive
    node.capabilities = body.capabilities.model_dump() | {"worker_slots": body.max_concurrency}
    node.version = body.version
    result = NodeHeartbeatReply(status=node.status)
    await session.commit()
    return result


async def cluster_view(session):
    nodes = (
        await session.scalars(
            select(JudgeNode).where(JudgeNode.deleted_at.is_(None)).order_by(JudgeNode.created_at)
        )
    ).all()
    now = await session.scalar(select(func.clock_timestamp()))
    current_by_node = dict(
        (
            await session.execute(
                select(JudgeAttempt.node_id, func.count())
                .select_from(Evaluation)
                .join(JudgeAttempt, JudgeAttempt.id == Evaluation.current_attempt_id)
                .where(JudgeAttempt.node_id.is_not(None), Evaluation.state.in_(ACTIVE))
                .group_by(JudgeAttempt.node_id)
            )
        ).all()
    )
    views = []
    for node in nodes:
        data = {name: getattr(node, name) for name in JudgeNodeView.model_fields}
        data["status"] = _status(node, now)
        data["active_jobs"] = max(
            current_by_node.get(node.node_id, 0), node.active_jobs if _fresh(node, now) else 0
        )
        data["max_concurrency"] = min(
            node.max_concurrency, node.capabilities.get("worker_slots") or node.max_concurrency
        )
        views.append(JudgeNodeView.model_validate(data))

    bucket = case(
        (Evaluation.self_test_id.is_not(None), "realtime"),
        (Evaluation.rejudge_operation_id.is_not(None), "rejudge"),
        (Submission.contest_key.is_not(None), "contest"),
        else_="normal",
    )
    queued = (
        await session.execute(
            select(bucket, func.count())
            .select_from(Evaluation)
            .outerjoin(Submission, Submission.id == Evaluation.submission_id)
            .where(Evaluation.state == "queued")
            .group_by(bucket)
        )
    ).all()
    active = await session.scalar(
        select(func.count()).select_from(Evaluation).where(Evaluation.state.in_(ACTIVE))
    )
    return JudgeClusterView(
        nodes=views,
        online_nodes=sum(node.status == "online" for node in views),
        total_slots=sum(
            node.max_concurrency for node in views if node.status in ("online", "draining")
        ),
        active_jobs=active,
        queue_depth=JudgeQueueDepth(**dict(queued)),
    )
