"""Read only. No claims, attempt writes, or changes to legacy capacity."""

from sqlalchemy import and_, func, select, text

from kf_oj.contracts.judge_control import NodePulse, WorkerCapabilities
from kf_oj.contracts.judge_registry import NodeFault, ShadowCluster, ShadowNode

from .cluster import ACTIVE, HEARTBEAT_TTL
from .models import Evaluation, JudgeAttempt, JudgeNode, JudgeNodeSession


def _project(node, s, now, reservations, inflight):
    cap = WorkerCapabilities.model_validate(s.snapshot)
    pulse = NodePulse.model_validate(s.telemetry) if s.telemetry else None
    age = int((now - s.heartbeat_at).total_seconds() * 1000) if s.heartbeat_at else None
    fresh = age is not None and 0 <= age < HEARTBEAT_TTL * 1000
    mode = node.desired_mode
    status = "online"
    if mode == "disabled":
        status = "disabled"
    elif not fresh or s.invalidated_at:
        status = "offline"
    elif mode != "online" or pulse.local_draining:
        status = "draining"

    blocked = None
    if s.invalidated_at:
        blocked = "invalidated"
    elif not pulse:
        blocked = "unconfirmed"
    elif not fresh:
        blocked = "stale"
    elif mode != "online":
        blocked = mode
    elif pulse.local_draining:
        blocked = "drain"
    elif not node.resource_template:
        blocked = "unconfigured"
    elif pulse.applied_policy_revision != node.policy_revision:
        blocked = "unconfirmed"
    elif not pulse.ready:
        blocked = "not_ready"
    elif reservations:
        # Pre-router attempts have no immutable helper/CPU/memory reservation.
        # Neither age nor an idle heartbeat proves cleanup across generations.
        blocked = "cleanup_pending"
    budget = cap.resource_budget
    slots = (
        0
        if blocked
        else min(
            cap.capacity_slots,
            node.max_concurrency,
            cap.factory_max_runs,
            node.resource_template["capabilities"]["capacity_slots"],
            budget.cpu_millicores // cap.task_cpu_millicores,
        )
    )
    known = node.resource_template and not reservations
    return ShadowNode(
        worker_id=node.node_id,
        display_name=node.display_name,
        hostname=s.hostname,
        region=s.region,
        worker_version=s.worker_version,
        session_epoch=s.epoch,
        instance_id=s.instance_id,
        heartbeat_at=s.heartbeat_at,
        heartbeat_age_ms=age,
        telemetry=pulse,
        capability_digest=s.capability_digest,
        capacity_slots=s.capacity_slots,
        max_concurrency=node.max_concurrency,
        policy_revision=node.policy_revision,
        weight=node.weight,
        tags=node.trusted_tags,
        desired_mode=mode,
        status=status,
        blocked_by=blocked,
        ready_slots=slots,
        free_slots=max(0, slots - reservations),
        reservations=reservations,
        inflight=inflight,
        free_cpu_millicores=budget.cpu_millicores if known else None,
        free_memory_bytes=budget.memory_bytes if known else None,
        capabilities=cap,
    )


async def shadow_cluster(db, node_id=None):
    # The API uses a dedicated transaction. All projections share one MVCC snapshot.
    await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    now = await db.scalar(select(func.clock_timestamp()))
    query = (
        select(JudgeNode, JudgeNodeSession)
        .join(
            JudgeNodeSession,
            and_(
                JudgeNodeSession.node_id == JudgeNode.node_id,
                JudgeNodeSession.epoch == JudgeNode.session_epoch,
            ),
        )
        .where(JudgeNode.deleted_at.is_(None), JudgeNode.control_version == 2)
        .order_by(JudgeNode.node_id)
    )
    if node_id:
        query = query.where(JudgeNode.node_id == node_id)
    rows = (await db.execute(query)).all()
    workers = [node.node_id for node, _ in rows]
    counts = {}
    faults = []
    if workers:
        outstanding = await db.execute(
            select(
                JudgeAttempt.worker_id,
                func.count(),
                func.count().filter(
                    and_(
                        Evaluation.current_attempt_id == JudgeAttempt.id,
                        Evaluation.state.in_(ACTIVE),
                    )
                ),
            )
            .join(Evaluation, Evaluation.id == JudgeAttempt.evaluation_id)
            .where(
                JudgeAttempt.worker_id.in_(workers),
                JudgeAttempt.cleanup_complete.is_distinct_from(True),
            )
            .group_by(JudgeAttempt.worker_id)
        )
        counts = {worker: (total, active) for worker, total, active in outstanding}
        timeline = await db.execute(
            text("""
            SELECT worker_id, id AS attempt_id, stage, cleanup_complete,
                coalesce(interrupted_at,retry_scheduled_at,revoked_at,expires_at) AS observed_at,
                CASE WHEN interrupted_at IS NOT NULL THEN 'interrupted'
                     WHEN retry_scheduled_at IS NOT NULL THEN 'retry_scheduled'
                     WHEN revoked_at IS NOT NULL THEN 'revoked' ELSE 'lease_expired' END AS event
            FROM judge_attempts
            WHERE worker_id = ANY(CAST(:workers AS uuid[])) AND
                (interrupted_at IS NOT NULL OR retry_scheduled_at IS NOT NULL
                OR (cleanup_complete IS DISTINCT FROM TRUE AND
                    (revoked_at IS NOT NULL OR expires_at<=:now)))
            ORDER BY observed_at DESC,id DESC LIMIT 20"""),
            {"workers": workers, "now": now},
        )
        faults = [NodeFault.model_validate(r) for r in timeline.mappings()]
    views = [_project(n, s, now, *counts.get(n.node_id, (0, 0))) for n, s in rows]
    return ShadowCluster(
        sampled_at=now,
        nodes=views,
        ready_slots=sum(n.ready_slots for n in views),
        free_slots=sum(n.free_slots for n in views),
        recent_faults=faults,
    )
