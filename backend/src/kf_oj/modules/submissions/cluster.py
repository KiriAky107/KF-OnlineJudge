"""Operations for the judge node registry. Coordinator owns evaluation transitions."""

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, select, text

from kf_oj.contracts import judging_v2 as v2
from kf_oj.contracts.judge_control import WorkerCapabilities
from kf_oj.contracts.judge_nodes import (
    CreateJudgeNode,
    JudgeClusterView,
    JudgeDispatchStatus,
    JudgeNodeToken,
    JudgeNodeView,
    JudgeQueueDepth,
    NodeHeartbeat,
    NodeHeartbeatReply,
)
from kf_oj.modules.identity.public import AdministrationPort, Principal
from kf_oj.modules.submissions.models import Evaluation, JudgeAttempt, JudgeNode, JudgeNodeAudit

ACTIVE = ("claimed", "compiling", "running", "cancelling")
HEARTBEAT_TTL = 15


class NodeRejected(Exception):
    pass


class UnauthorizedConfiguration(Exception):
    pass


class RetryMismatch(UnauthorizedConfiguration):
    def __init__(self, required: int):
        self.required = required
        super().__init__(f"node retry limit below cluster retry budget ({required})")


class NodeConflict(Exception):
    def __init__(self, *, pending_cleanup=0):
        self.pending_cleanup = pending_cleanup


@dataclass(frozen=True)
class NodeAdministrator:
    identity: AdministrationPort
    principal: Principal

    async def authorize(self, db) -> UUID:
        # Take the target lock (node, ticket or router) first. Revocation that
        # committed while waiting must be visible to this transaction.
        if not db.in_transaction():
            await db.begin()
        await self.identity.require_administrator(db, self.principal)
        return self.principal.account_id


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


def check_capacity(cap: WorkerCapabilities, admission: v2.NodeAdmission | None):
    try:
        cap.validate_budget()
    except ValueError as exc:
        raise UnauthorizedConfiguration(str(exc)) from None
    if isinstance(admission, v2.AdmissionRegistry):
        admission = admission.legacy or admission.multi_runtime
    # Coordinator caps a job at four attempts, including its initial grant.
    legacy, multi = cap.policies
    required = min(admission.max_retries, 3) if admission else 0
    if (legacy or multi).max_retries < required:
        raise RetryMismatch(required)


def _fits_idle(cap, allowed, manifest):
    if allowed and manifest.language not in allowed:
        return False
    if isinstance(manifest, v2.JobManifest):
        if manifest.io_mode != "stdio" and not cap.file_io:
            return False
        if manifest.judge_mode == v2.JudgeMode.INTERACTIVE and (
            not manifest.checker
            or manifest.run_limits.memory_bytes + manifest.checker.run_limits.memory_bytes
            > cap.resource_budget.memory_bytes
        ):
            return False
    try:
        v2.admit_manifest(cap.admission, manifest, 1)
    except ValueError:
        return False
    return True


async def judge_group_available(session, group, version_ids, admission):
    from kf_oj.modules.problems.public import (
        contest_judging_manifests,
        contest_judging_requirements,
    )

    if await session.scalar(text("SELECT mode='dynamic' FROM judge_router")):
        eligible = await session.execute(
            text("""
            SELECT s.snapshot,n.allowed_languages FROM judge_router_capacity c
            JOIN judge_nodes n USING(node_id)
            JOIN judge_node_sessions s ON s.node_id=n.node_id AND s.epoch=n.session_epoch
            WHERE c.ready_slots>0 AND n.workload<>'daily_only'
              AND jsonb_exists(n.trusted_tags,:group)
        """),
            {"group": group},
        )
        nodes = []
        for snapshot, allowed in eligible:
            cap = WorkerCapabilities.model_validate(snapshot)
            try:
                check_capacity(cap, admission)
            except UnauthorizedConfiguration:
                continue
            nodes.append((cap, allowed))
        if not nodes or not admission:
            return False
        # Reservations are transient. Check the same worst-case submission as publication
        # against both policies, including the checker runtime and simultaneous stages.
        try:
            async for manifest in contest_judging_manifests(session, version_ids):
                v2.admit_manifest(admission, manifest, 1)
                if not any(_fits_idle(cap, allowed, manifest) for cap, allowed in nodes):
                    return False
        except ValueError:
            return False
        return True

    requirements = await contest_judging_requirements(session, version_ids)
    if len(requirements) != len(version_ids):
        return False
    nodes = (
        await session.scalars(
            select(JudgeNode).where(
                JudgeNode.deleted_at.is_(None),
                JudgeNode.status == "online",
                ~JudgeNode.drain_requested,
                JudgeNode.last_heartbeat_at
                > func.clock_timestamp() - timedelta(seconds=HEARTBEAT_TTL),
                JudgeNode.capabilities.contains({"tags": [group], "ready": True}),
            )
        )
    ).all()
    # Busy slots still count as configured capacity. Different nodes in the
    # group may cover different languages, but each route must be complete.
    return bool(nodes) and all(
        any(
            language in node.supported_languages
            and schema in node.capabilities.get("manifest_versions", (1, 2))
            and (mode != "spj" or node.supports_spj)
            and (mode != "interactive" or node.supports_interactive)
            and (io == "stdio" or node.capabilities.get("file_io"))
            for node in nodes
        )
        for languages, schema, mode, io in requirements
        for language in languages
    )


def _legacy_state(node):
    return {
        "desired_mode": "deleted" if node.deleted_at else node.desired_mode,
        "status": node.status,
        "max_concurrency": node.max_concurrency,
        "drain_requested": node.drain_requested,
    }


def _legacy_audit(session, node, actor, action, request_id, before):
    session.add(
        JudgeNodeAudit(
            id=uuid4(),
            actor_id=actor,
            action=f"legacy_{action}",
            node_id=node.node_id,
            epoch=node.session_epoch,
            request_id=request_id,
            details={
                "operation": action,
                "revision": node.policy_revision,
                "before": before,
                "after": _legacy_state(node),
            },
        )
    )


async def create_node(session, admin: NodeAdministrator, body: CreateJudgeNode, request_id: UUID):
    actor = await admin.authorize(session)
    node = JudgeNode(node_id=uuid4(), **body.model_dump())
    result = _issue(node)
    session.add(node)
    await session.flush()
    _legacy_audit(session, node, actor, "create", request_id, None)
    await session.commit()
    return result


async def change_node(
    session, admin: NodeAdministrator, node_id: UUID, action: str, request_id: UUID
):
    node = await _locked(session, node_id)
    actor = await admin.authorize(session)
    if node is None:
        raise NodeRejected
    now = await session.scalar(select(func.clock_timestamp()))
    if node.control_version != 1:
        # Session policies require a revision and audited administrator identity.
        raise NodeConflict
    before = _legacy_state(node)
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
        pending = await session.scalar(
            select(func.count())
            .select_from(JudgeAttempt)
            .where(JudgeAttempt.worker_id == node_id, JudgeAttempt.cleanup_complete.is_not(True))
        )
        if pending:
            raise NodeConflict(pending_cleanup=pending)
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
    if action in ("enable", "disable", "drain"):
        node.desired_mode = {"enable": "online", "disable": "disabled", "drain": "drain"}[action]
        node.policy_revision += 1
    node.updated_at = now
    _legacy_audit(session, node, actor, action, request_id, before)
    await session.commit()
    return result


async def record_heartbeat(session, node_id: UUID, token: str, body: NodeHeartbeat):
    digest = token_digest(token)
    if digest is None:
        raise NodeRejected
    node = await _locked(session, node_id)
    if node is None or not hmac.compare_digest(node.token_hash, digest):
        raise NodeRejected
    if node.control_version != 1:
        raise NodeConflict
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


async def cluster_view(session, *, slot_limit: int | None = None):
    from .admission import Priority

    nodes = (
        await session.scalars(
            select(JudgeNode)
            .where(JudgeNode.deleted_at.is_(None), JudgeNode.control_version == 1)
            .order_by(JudgeNode.created_at)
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

    counts = (
        await session.execute(
            text("""SELECT priority,count(*) AS waiting,
                      count(*) FILTER (WHERE not_before<=statement_timestamp()) AS ready,
                      count(*) FILTER (WHERE attempts_count>0 AND not_before>statement_timestamp())
                       AS backing_off
                    FROM evaluations WHERE state='queued' GROUP BY priority""")
        )
    ).all()
    queued = {row.priority: row.waiting for row in counts}
    urgent = any(row.priority >= Priority.CONTEST and row.ready for row in counts)
    active = await session.scalar(
        select(func.count()).select_from(Evaluation).where(Evaluation.state.in_(ACTIVE))
    )
    total_slots = sum(
        node.max_concurrency for node in views if node.status in ("online", "draining")
    )
    effective_slots = slot_limit or total_slots
    pressure_jobs = active
    if await session.scalar(text("SELECT mode='dynamic' FROM judge_router")):
        effective_slots, pressure_jobs = (
            await session.execute(
                text("""
            SELECT coalesce(sum(ready_slots),0),coalesce(sum(inflight),0)
            FROM judge_router_capacity WHERE ready_slots>0
        """)
            )
        ).one()
    metrics = (
        await session.execute(
            text("""SELECT
                (SELECT count(*) FROM evaluations WHERE dead_lettered_at>=:hour) AS dead_letters,
                (SELECT count(*) FROM judge_attempts WHERE retry_scheduled_at>=:hour) AS retries,
                percentile_cont(0.5) WITHIN GROUP (ORDER BY wait_ms)
                    FILTER (WHERE number=1)::bigint AS wait_p50_ms,
                percentile_cont(0.95) WITHIN GROUP (ORDER BY wait_ms)
                    FILTER (WHERE number=1)::bigint AS wait_p95_ms,
                avg(judge_ms)::bigint AS mean_judge_ms,
                avg((retry_scheduled_at IS NOT NULL)::integer)::double precision AS retry_rate
                FROM (
                    SELECT a.number,a.retry_scheduled_at,
                        extract(epoch FROM (a.created_at-e.created_at))*1000 AS wait_ms,
                        extract(epoch FROM (coalesce(a.interrupted_at,a.revoked_at)
                            -a.created_at))*1000 AS judge_ms
                    FROM judge_attempts a JOIN evaluations e ON e.id=a.evaluation_id
                    WHERE a.created_at>=:hour
                ) recent"""),
            {"hour": now - timedelta(hours=1)},
        )
    ).one()
    return JudgeClusterView(
        nodes=views,
        online_nodes=sum(node.status == "online" for node in views),
        total_slots=total_slots,
        active_jobs=active,
        queue_depth=JudgeQueueDepth(
            realtime=queued.get(Priority.SELF_TEST, 0),
            contest=queued.get(Priority.CONTEST, 0),
            normal=queued.get(Priority.NORMAL, 0),
            rejudge=queued.get(Priority.REJUDGE, 0),
        ),
        dispatch=JudgeDispatchStatus(
            rejudge_throttled=urgent
            or bool(effective_slots and pressure_jobs * 2 >= effective_slots),
            waiting_for_retry=sum(row.backing_off for row in counts),
            retries_last_hour=metrics.retries,
            dead_letters_last_hour=metrics.dead_letters,
            wait_p50_ms=metrics.wait_p50_ms,
            wait_p95_ms=metrics.wait_p95_ms,
            mean_judge_ms=metrics.mean_judge_ms,
            retry_rate=metrics.retry_rate,
        ),
    )
