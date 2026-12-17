"""Administrator projection over the same reservation view used for dispatch."""

from sqlalchemy import and_, func, select, text

from kf_oj.contracts.judge_control import NodePulse, WorkerCapabilities
from kf_oj.contracts.judge_registry import GroupQueue, NodeFault, ShadowCluster, ShadowNode

from .cluster import HEARTBEAT_TTL
from .models import JudgeNode, JudgeNodeSession


def _project(node, s, now, capacity):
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
        min_weight=(node.resource_template or {}).get("min_weight", 100),
        max_weight=(node.resource_template or {}).get("max_weight", 100),
        health_revision=capacity.health_revision,
        health_score=round(capacity.health_score, 1),
        failures=capacity.failures,
        circuit=capacity.circuit,
        open_until=capacity.open_until,
        probe_busy=capacity.probe_id is not None,
        diagnostic_id=capacity.diagnostic_id,
        tags=node.trusted_tags,
        desired_mode=mode,
        status=status,
        blocked_by=capacity.blocked_by,
        safe_slots=capacity.safe_slots,
        approved_tags=(node.resource_template or {}).get("tags", []),
        workload=node.workload,
        allowed_languages=node.allowed_languages,
        ready_slots=capacity.ready_slots,
        free_slots=capacity.free_slots,
        reservations=capacity.reservations,
        inflight=capacity.inflight,
        free_helpers=capacity.free_helpers if node.resource_template else None,
        free_cpu_millicores=capacity.free_cpu if node.resource_template else None,
        free_memory_bytes=capacity.free_memory if node.resource_template else None,
        capabilities=cap,
    )


async def shadow_cluster(db, node_id=None, fault_offset=0):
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
        capacities = await db.execute(
            text(
                "SELECT * FROM judge_router_capacity WHERE node_id = ANY(CAST(:workers AS uuid[]))"
            ),
            {"workers": workers},
        )
        counts = {row.node_id: row for row in capacities}
        timeline = await db.execute(
            text("""
            SELECT worker_id, id AS attempt_id, stage, cleanup_complete,health_event,
                coalesce(interrupted_at,retry_scheduled_at,revoked_at,expires_at) AS observed_at,
                CASE WHEN interrupted_at IS NOT NULL THEN 'interrupted'
                     WHEN retry_scheduled_at IS NOT NULL THEN 'retry_scheduled'
                     WHEN revoked_at IS NOT NULL THEN 'revoked' ELSE 'lease_expired' END AS event
            FROM judge_attempts
            WHERE worker_id = ANY(CAST(:workers AS uuid[])) AND
                (interrupted_at IS NOT NULL OR retry_scheduled_at IS NOT NULL
                OR (cleanup_complete IS DISTINCT FROM TRUE AND
                    (revoked_at IS NOT NULL OR expires_at<=:now)))
            ORDER BY observed_at DESC,id DESC LIMIT 20 OFFSET :offset"""),
            {"workers": workers, "now": now, "offset": fault_offset},
        )
        faults = [NodeFault.model_validate(r) for r in timeline.mappings()]
    views = [_project(n, s, now, counts[n.node_id]) for n, s in rows]
    router = (await db.execute(text("SELECT mode,strategy,revision FROM judge_router"))).one()
    groups = await db.execute(
        text("""
        SELECT c.judge_node_group AS "group",count(*) AS queued,
               floor(extract(epoch FROM statement_timestamp()-min(e.not_before)))::bigint
                    AS oldest_wait_seconds
        FROM evaluations e LEFT JOIN submissions s ON s.id=e.submission_id
        LEFT JOIN self_tests st ON st.id=e.self_test_id
        LEFT JOIN scheduled_contests c ON c.key=coalesce(s.contest_key,st.contest_key)
          AND c.starts_at<=statement_timestamp() AND c.ends_at>statement_timestamp()
        WHERE e.state='queued' AND e.cancel_requested_at IS NULL
          AND e.not_before<=statement_timestamp()
        GROUP BY c.judge_node_group ORDER BY oldest_wait_seconds DESC LIMIT 64""")
    )
    return ShadowCluster(
        mode=router.mode,
        strategy=router.strategy,
        router_revision=router.revision,
        groups=[GroupQueue.model_validate(row) for row in groups.mappings()],
        sampled_at=now,
        nodes=views,
        ready_slots=sum(n.ready_slots for n in views),
        free_slots=sum(n.free_slots for n in views),
        recent_faults=faults,
    )
