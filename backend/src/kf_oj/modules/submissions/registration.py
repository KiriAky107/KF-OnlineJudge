"""Node identity and session transitions. Node row locks serialize all changes."""

import hashlib
import hmac
import secrets
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from kf_oj.contracts.judge_control import (
    NodeCommand,
    NodePolicy,
    NodePulse,
    NodeRegister,
    NodeRegistered,
    PulseReply,
    RegistrationExpired,
    RegistrationRetryMismatch,
    WorkerCapabilities,
    canonical,
)
from kf_oj.contracts.judge_registry import (
    EnrollmentTemplate,
    EnrollmentTicket,
    IssueEnrollment,
    ResetCircuit,
    UpdateNodePolicy,
    UpdateStrategy,
)
from kf_oj.contracts.judging_v2 import AdmissionPolicy

from .cluster import (
    HEARTBEAT_TTL,
    NodeAdministrator,
    NodeConflict,
    NodeRejected,
    RetryMismatch,
    UnauthorizedConfiguration,
    _fresh,
    _locked,
    check_capacity,
    token_digest,
)
from .commands import audit_event, deliver, safe_reason
from .models import JudgeEnrollment, JudgeNode, JudgeNodeAudit, JudgeNodeSession

TTL = timedelta(seconds=HEARTBEAT_TTL)


def audit(db, action, *, actor=None, ticket=None, node=None):
    db.add(
        JudgeNodeAudit(
            id=uuid4(),
            actor_id=actor,
            action=action,
            enrollment_id=ticket.id if ticket else None,
            node_id=node.node_id if node else None,
            epoch=node.session_epoch if node else None,
        )
    )


async def issue_enrollment(db, admin: NodeAdministrator, body: IssueEnrollment, admission):
    actor = await admin.authorize(db)
    check_capacity(body.template.capabilities, admission)
    now = await db.scalar(select(func.clock_timestamp()))
    token = secrets.token_hex(32)
    ticket = JudgeEnrollment(
        id=uuid4(),
        ticket_hash=token_digest(token),
        actor_id=actor,
        template=body.template.model_dump(mode="json"),
        expires_at=now + timedelta(seconds=body.ttl_seconds),
    )
    db.add(ticket)
    await db.flush()
    audit(db, "issue", actor=actor, ticket=ticket)
    await db.commit()
    return EnrollmentTicket(enrollment_id=ticket.id, ticket=token, expires_at=ticket.expires_at)


async def revoke_enrollment(db, admin: NodeAdministrator, enrollment_id):
    ticket = await db.get(JudgeEnrollment, enrollment_id, with_for_update=True)
    actor = await admin.authorize(db)
    if not ticket or ticket.consumed_at or ticket.revoked_at:
        raise NodeConflict
    ticket.revoked_at = await db.scalar(select(func.clock_timestamp()))
    audit(db, "revoke", actor=actor, ticket=ticket)
    await db.commit()


def _fits(actual, limit):
    return bool(
        limit
        and actual.toolchain == limit.toolchain
        and actual.compile_ceiling.fits(limit.compile_ceiling)
        and actual.run_ceiling.fits(limit.run_ceiling)
    )


def _authorize(template: EnrollmentTemplate, body: NodeRegister):
    cap = body.capabilities
    limit = template.capabilities
    if (
        (template.worker_id and template.worker_id != body.worker_id)
        or template.region != body.region
        or not set(body.tags) <= set(template.tags)
        or not template.min_weight <= body.requested_weight <= template.max_weight
        or cap.factory_config_digest != limit.factory_config_digest
        or cap.runtime_catalog_digest != limit.runtime_catalog_digest
        or cap.factory_max_runs > limit.factory_max_runs
        or cap.capacity_slots > limit.capacity_slots
        or cap.task_cpu_millicores != limit.task_cpu_millicores
        or cap.resource_budget.cpu_millicores > limit.resource_budget.cpu_millicores
        or cap.resource_budget.memory_bytes > limit.resource_budget.memory_bytes
        or (cap.file_io and not limit.file_io)
        or not set(cap.checker_modes) <= set(limit.checker_modes)
        or not set(cap.supported_actions) <= set(limit.supported_actions)
    ):
        raise UnauthorizedConfiguration
    for policy, allowed in zip(cap.policies, limit.policies, strict=True):
        if not policy:
            continue
        if not allowed or any(
            getattr(policy, key) > getattr(allowed, key)
            for key in (
                "max_concurrent_jobs",
                "prefetch",
                "max_retries",
                "max_job_wall_time_us",
                "max_package_bytes",
            )
        ):
            raise UnauthorizedConfiguration
        if isinstance(policy, AdmissionPolicy):
            languages = {item.language: item for item in allowed.capabilities}
            if not all(_fits(item, languages.get(item.language)) for item in policy.capabilities):
                raise UnauthorizedConfiguration
        elif not _fits(policy, allowed):
            raise UnauthorizedConfiguration


def _registered(s: JudgeNodeSession):
    return NodeRegistered(
        control_version=2,
        node_id=s.node_id,
        instance_id=s.instance_id,
        session_epoch=s.epoch,
        policy_revision=s.registered_policy_revision,
        capability_digest=s.capability_digest,
        status="offline",
        heartbeat_interval_ms=5000,
        heartbeat_ttl_ms=HEARTBEAT_TTL * 1000,
        server_time_ms=int(s.created_at.timestamp() * 1000),
    )


async def register_node(db, token: str, body: NodeRegister, admission):
    digest = token_digest(token)
    if not digest:
        raise NodeRejected
    ticket = None
    if body.auth_mode == "enroll":
        ticket = await db.scalar(
            select(JudgeEnrollment).where(JudgeEnrollment.ticket_hash == digest).with_for_update()
        )
        if not ticket or ticket.revoked_at:
            raise NodeRejected
    node = await _locked(db, body.worker_id)
    now = await db.scalar(select(func.clock_timestamp()))
    if ticket:
        if ticket.expires_at <= now or (
            ticket.consumed_at
            and (
                ticket.worker_id != body.worker_id or ticket.registration_id != body.registration_id
            )
        ):
            raise NodeRejected
        if bool(node) != bool(ticket.consumed_at):
            raise NodeConflict
        if digest == body.new_token_hash:
            raise UnauthorizedConfiguration
        _authorize(EnrollmentTemplate.model_validate(ticket.template), body)
    elif not node or not hmac.compare_digest(node.token_hash, digest):
        raise NodeRejected

    # A lost enrollment reply may be queried with the matching long-term token.
    # Bind the credential hash, even when the caller switches to resume.
    request = body.model_dump(mode="json", exclude={"auth_mode", "new_token_hash"})
    request["token_hash"] = body.new_token_hash or digest
    fingerprint = hashlib.sha256(canonical(request)).hexdigest()
    current = None
    if node and node.session_epoch:
        current = await db.get(JudgeNodeSession, (node.node_id, node.session_epoch))
        if current.registration_id == body.registration_id:
            if current.invalidated_at or current.request_digest != fingerprint:
                raise NodeConflict
            if now - (current.heartbeat_at or current.created_at) >= TTL:
                if ticket:
                    raise NodeConflict
                return RegistrationExpired(
                    control_version=2,
                    node_id=node.node_id,
                    registration_id=current.registration_id,
                    instance_id=current.instance_id,
                    session_epoch=current.epoch,
                ), False
            return _registered(current), False
        if not current.invalidated_at and now - (current.heartbeat_at or current.created_at) < TTL:
            raise NodeConflict
    if node:
        if (
            ticket
            or body.previous_epoch != node.session_epoch
            or (not current and _fresh(node, now))
        ):
            raise NodeConflict
        if node.resource_template:
            _authorize(EnrollmentTemplate.model_validate(node.resource_template), body)
    # A replay of an already committed request must still receive its original
    # receipt, even if the cluster retry policy changed in the meantime.
    try:
        check_capacity(body.capabilities, admission)
    except RetryMismatch as exc:
        return RegistrationRetryMismatch(
            control_version=2,
            node_id=body.worker_id,
            registration_id=body.registration_id,
            instance_id=body.instance_id,
            previous_epoch=body.previous_epoch,
            required_retries=exc.required,
        ), False
    if node is None:
        node = JudgeNode(
            node_id=body.worker_id,
            token_hash=body.new_token_hash,
            session_epoch=0,
            display_name=body.hostname[:80],
            max_concurrency=ticket.template["capabilities"]["capacity_slots"],
            resource_template=ticket.template,
            trusted_tags=body.tags,
            weight=body.requested_weight,
            policy_revision=1,
        )
        db.add(node)

    if current and not current.invalidated_at:
        current.invalidated_at = now
    node.control_version = 2
    node.session_epoch += 1
    # Session readiness never enters the legacy Coordinator predicate.
    node.capabilities = {}
    node.last_heartbeat_at = None
    node.active_jobs = 0
    if node.status != "disabled":
        node.status = "offline"
    node.updated_at = now
    session = JudgeNodeSession(
        node_id=node.node_id,
        epoch=node.session_epoch,
        instance_id=body.instance_id,
        registration_id=body.registration_id,
        request_digest=fingerprint,
        created_at=now,
        hostname=body.hostname,
        region=body.region,
        worker_version=body.worker_version,
        registered_policy_revision=node.policy_revision,
        capacity_slots=body.capabilities.capacity_slots,
        snapshot=body.capabilities.snapshot(),
        capability_digest=body.capabilities.digest(),
    )
    try:
        await db.flush()
        if ticket:
            ticket.consumed_at = now
            ticket.worker_id = node.node_id
            ticket.registration_id = body.registration_id
        db.add(session)
        audit(db, body.auth_mode, ticket=ticket, node=node)
        await db.commit()
    except IntegrityError:
        # Includes concurrent UUID collisions and previously consumed request IDs.
        await db.rollback()
        raise NodeConflict from None
    return _registered(session), bool(ticket)


async def record_pulse(db, node_id, token: str, body: NodePulse, admission):
    digest = token_digest(token)
    if not digest:
        raise NodeRejected
    node = await _locked(db, node_id)
    if not node or not hmac.compare_digest(node.token_hash, digest):
        raise NodeRejected
    if node.control_version != 2 or node.session_epoch != body.session_epoch:
        raise NodeConflict
    s = await db.get(JudgeNodeSession, (node_id, node.session_epoch))
    now = await db.scalar(select(func.clock_timestamp()))
    sample = body.model_dump(mode="json")
    if (
        s.invalidated_at
        or s.instance_id != body.instance_id
        or s.capability_digest != body.capability_digest
        or now - (s.heartbeat_at or s.created_at) >= TTL
        or body.heartbeat_seq < s.heartbeat_seq
        or (body.heartbeat_seq == s.heartbeat_seq and sample != s.telemetry)
        or body.applied_policy_revision > node.policy_revision
        or (s.telemetry and body.applied_policy_revision < s.telemetry["applied_policy_revision"])
    ):
        raise NodeConflict
    # A policy change must also fence previously registered workers.
    check_capacity(WorkerCapabilities.model_validate(s.snapshot), admission)
    if body.active_jobs + body.idle_slots > s.capacity_slots:
        raise UnauthorizedConfiguration
    if body.heartbeat_seq > s.heartbeat_seq:
        # Keep a receipt when a changed policy is first acknowledged in this session.
        # The pulse also carries the latest acknowledgement for the live projection.
        if (
            node.policy_revision > 1
            and body.applied_policy_revision == node.policy_revision
            and (s.telemetry or {}).get("applied_policy_revision") != node.policy_revision
        ):
            db.add(
                JudgeNodeAudit(
                    id=uuid4(),
                    node_id=node_id,
                    epoch=s.epoch,
                    action="policy_applied",
                    details={
                        "policy_revision": node.policy_revision,
                        "heartbeat_seq": body.heartbeat_seq,
                    },
                )
            )
        s.heartbeat_at = now
        s.heartbeat_seq = body.heartbeat_seq
        s.telemetry = sample
        node.last_heartbeat_at = node.updated_at = now
        node.active_jobs = min(body.active_jobs, node.max_concurrency)
    policy = _policy(node)
    status = (
        "disabled"
        if node.desired_mode == "disabled"
        else ("draining" if body.local_draining or node.desired_mode != "online" else "online")
    )
    node.status = status
    result = PulseReply(
        command=await deliver(db, node, s, now),
        control_version=2,
        policy=policy,
        status=status,
        reregister=False,
        server_time_ms=int(s.heartbeat_at.timestamp() * 1000),
    )
    await db.commit()
    return result


def _policy(node):
    return NodePolicy(
        control_version=2,
        node_id=node.node_id,
        session_epoch=node.session_epoch,
        policy_revision=node.policy_revision,
        desired_mode=node.desired_mode,
        weight=node.weight,
        max_concurrency=node.max_concurrency,
        tags=node.trusted_tags,
        workload=node.workload,
        allowed_languages=node.allowed_languages,
    )


async def update_node_policy(db, admin: NodeAdministrator, node_id, change: UpdateNodePolicy):
    node = await _locked(db, node_id)
    actor = await admin.authorize(db)
    if not node or node.control_version != 2:
        raise NodeConflict
    previous = _policy(node).model_dump(mode="json")
    request = change.model_dump(mode="json", exclude_none=True)

    if not safe_reason(change.reason):
        audit_event(
            db,
            node,
            actor,
            "policy_rejected",
            change.request_id,
            code="invalid_reason",
            revision=node.policy_revision,
        )
        await db.commit()
        raise UnauthorizedConfiguration

    async def record(action, result=None):
        db.add(
            JudgeNodeAudit(
                id=uuid4(),
                actor_id=actor,
                node_id=node_id,
                epoch=node.session_epoch,
                action=action,
                request_id=change.request_id,
                details={"request": request, "before": previous, "after": result},
            )
        )
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            raise NodeConflict from None

    receipt = await db.scalar(
        select(JudgeNodeAudit).where(
            JudgeNodeAudit.action == "policy", JudgeNodeAudit.request_id == change.request_id
        )
    )
    if (
        receipt
        and receipt.actor_id == actor
        and receipt.node_id == node_id
        and receipt.details["request"] == request
    ):
        result = NodePolicy.model_validate(receipt.details["after"])
        await record("policy_replay")
        return result
    if (
        receipt
        or node.session_epoch != change.session_epoch
        or node.policy_revision != change.expected_revision
    ):
        await record("policy_conflict")
        raise NodeConflict
    safe = await db.scalar(
        text("SELECT safe_slots FROM judge_router_capacity WHERE node_id=:id"), {"id": node_id}
    )
    session = await db.get(JudgeNodeSession, (node_id, node.session_epoch))
    if (
        not change.reason.strip()
        or not safe
        or change.max_concurrency > safe
        or (
            change.weight is not None
            and not node.resource_template.get("min_weight", 100)
            <= change.weight
            <= node.resource_template.get("max_weight", 100)
        )
        or not set(change.tags) <= set(node.resource_template["tags"])
        or not set(change.allowed_languages) <= set(session.snapshot["supported_languages"])
    ):
        await record("policy_rejected")
        raise UnauthorizedConfiguration
    node.desired_mode = "drain" if change.desired_mode == "draining" else change.desired_mode
    node.drain_requested = node.desired_mode != "online"
    node.status = "disabled" if node.desired_mode == "disabled" else "draining"
    node.max_concurrency = change.max_concurrency
    node.active_jobs = min(node.active_jobs, node.max_concurrency)
    node.trusted_tags = change.tags
    if change.weight is not None:
        node.weight = change.weight
    node.workload = change.workload
    node.allowed_languages = change.allowed_languages
    node.policy_revision += 1
    node.updated_at = await db.scalar(select(func.clock_timestamp()))
    result = _policy(node)
    await record("policy", result.model_dump(mode="json"))
    return result


async def _router_action(db, actor, action, change, node_id=None):
    if not safe_reason(change.reason):
        raise UnauthorizedConfiguration
    row = await db.scalar(
        select(JudgeNodeAudit).where(
            JudgeNodeAudit.request_id == change.request_id,
            JudgeNodeAudit.action.in_(("reset_circuit", "strategy")),
        )
    )
    if row and (
        row.actor_id != actor
        or row.action != action
        or row.node_id != node_id
        or row.details["request"] != change.model_dump(mode="json")
    ):
        raise NodeConflict
    return row


async def _save_action(db, actor, action, change, node_id=None, epoch=None, **details):
    db.add(
        JudgeNodeAudit(
            id=uuid4(),
            actor_id=actor,
            action=action,
            request_id=change.request_id,
            node_id=node_id,
            epoch=epoch,
            details={"request": change.model_dump(mode="json"), **details},
        )
    )
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise NodeConflict from None


async def update_strategy(db, admin: NodeAdministrator, change: UpdateStrategy):
    await db.execute(text("SELECT pg_advisory_xact_lock(1262907471,0)"))
    actor = await admin.authorize(db)
    if await _router_action(db, actor, "strategy", change):
        return
    before = await db.scalar(text("SELECT strategy FROM judge_router"))
    result = await db.execute(
        text("""UPDATE judge_router SET strategy=:strategy
        WHERE mode='dynamic' AND revision=:revision RETURNING revision"""),
        {"strategy": change.strategy, "revision": change.expected_revision},
    )
    if result.scalar_one_or_none() is None:
        raise NodeConflict
    await _save_action(db, actor, "strategy", change, before=before)


async def prepare_reset(db, admin: NodeAdministrator, node_id, change: ResetCircuit):
    node = await _locked(db, node_id)
    actor = await admin.authorize(db)
    if not node or node.control_version != 2:
        raise NodeConflict

    async def log(event):
        audit_event(
            db,
            node,
            actor,
            event,
            change.request_id,
            operation="reset_circuit",
            revision=change.policy_revision,
            reason=safe_reason(change.reason),
        )
        await db.commit()

    try:
        existing = await _router_action(db, actor, "reset_circuit", change, node_id)
    except (NodeConflict, UnauthorizedConfiguration):
        await log("reset_rejected")
        raise
    if existing:
        command = NodeCommand.model_validate(existing.details["command"])
        await log("reset_replay")
        return command
    health = (
        await db.execute(
            text("""SELECT health_revision,circuit FROM judge_router_capacity
        WHERE node_id=:id"""),
            {"id": node_id},
        )
    ).one_or_none()
    if (
        node.session_epoch != change.session_epoch
        or node.policy_revision != change.policy_revision
        or not health
        or health.health_revision != change.health_revision
        or health.circuit != "open"
    ):
        await log("reset_rejected")
        raise NodeConflict
    now = await db.scalar(select(func.clock_timestamp()))
    command = NodeCommand(
        control_version=2,
        node_id=node_id,
        session_epoch=node.session_epoch,
        policy_revision=node.policy_revision,
        command_id=change.request_id,
        command_seq=change.health_revision,
        action="reset_circuit",
        expires_at_ms=int(now.timestamp() * 1000) + 30000,
        language=None,
        health_revision=change.health_revision,
        cleanup=None,
    )
    await _save_action(
        db,
        actor,
        "reset_circuit",
        change,
        node_id,
        node.session_epoch,
        command=command.model_dump(mode="json"),
    )
    return command
