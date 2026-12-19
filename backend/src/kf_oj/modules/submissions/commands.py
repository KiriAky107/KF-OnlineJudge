"""One-shot node control. All transitions serialize on the registry's node lock."""

import hmac
import re
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from kf_oj.contracts.judge_control import NodeCommand, NodeReceipt
from kf_oj.contracts.judge_registry import AuditEntry, CommandView, NodeSnapshot, RequestCommand

from .cluster import (
    HEARTBEAT_TTL,
    NodeAdministrator,
    NodeConflict,
    NodeRejected,
    UnauthorizedConfiguration,
    _fresh,
    _locked,
    token_digest,
)
from .models import JudgeAttempt, JudgeNodeAudit, JudgeNodeSession
from .models import JudgeNodeCommand as Command
from .shadow import shadow_cluster

EXCLUSIVE = ("runtime_mount", "sandbox_smoke")
OPEN = ("accepted", "delivered", "running")


def safe_reason(reason):
    if not reason or re.search(
        r"[A-Za-z0-9_+/=-]{32,}|(?i:bearer|password|token|secret|://)", reason
    ):
        return ""
    return reason.strip()


def _connected(node, session, now):
    return (
        not session.invalidated_at
        and _fresh(node, now)
        and session.heartbeat_at
        and timedelta(0) <= now - session.heartbeat_at < timedelta(seconds=HEARTBEAT_TTL)
    )


def audit_event(db, node, actor, action, request_id, **details):
    db.add(
        JudgeNodeAudit(
            id=uuid4(),
            actor_id=actor,
            node_id=node.node_id,
            epoch=details.pop("epoch", node.session_epoch),
            action=action,
            request_id=request_id,
            details=details,
        )
    )


def _event(db, node, row, event, **extra):
    audit_event(
        db,
        node,
        row.actor_id,
        event,
        row.command_id,
        epoch=row.session_epoch,
        operation=row.command["action"],
        revision=row.command["policy_revision"],
        reason=row.reason,
        **extra,
    )


def _change(db, node, row, status, now, code=None):
    _event(db, node, row, "command_" + status, before=row.status, after=status, code=code)
    row.status = status
    row.updated_at = now


async def _refresh(db, node, row, now):
    if row.status not in OPEN:
        return
    cmd = row.command
    if cmd["action"] == "force_cleanup" and row.cleanup_requested_at:
        target = NodeCommand.model_validate(cmd).cleanup
        if await db.scalar(
            select(JudgeAttempt.cleanup_complete).where(
                JudgeAttempt.id == target.binding.attempt_id
            )
        ):
            _change(db, node, row, "succeeded", now, "stopped")
        elif row.status != "running":
            _change(db, node, row, "running", now, "cleanup_pending")
        return
    expired = now >= row.expires_at
    stale = (
        node.session_epoch != row.session_epoch or node.policy_revision != cmd["policy_revision"]
    )
    if cmd["action"] != "force_cleanup":
        stale = stale or not _fresh(node, now)
    if expired or stale:
        _change(
            db,
            node,
            row,
            "unknown" if row.status == "running" else "expired",
            now,
            "timeout" if expired else "policy_conflict",
        )


async def _current(db, node, now):
    row = await db.scalar(
        select(Command)
        .where(Command.node_id == node.node_id, Command.session_epoch == node.session_epoch)
        .order_by(Command.command_seq.desc())
        .limit(1)
    )
    if row:
        await _refresh(db, node, row, now)
    return row


async def _eligible(db, node, s, now, action, language):
    if not node.resource_template or action not in s.snapshot.get("supported_actions", []):
        return "unsupported"
    if not _connected(node, s, now) or node.desired_mode == "disabled":
        return "unavailable"
    pulse = s.telemetry or {}
    if pulse.get("applied_policy_revision") != node.policy_revision:
        return "unconfirmed"
    if language:
        admission = s.snapshot["admission"]
        multi = admission.get("multi_runtime") or admission
        if not any(c["language"] == language for c in multi.get("capabilities", [])):
            return "unsupported"
    if action in EXCLUSIVE:
        if (
            node.desired_mode != "maintenance"
            or not pulse.get("ready")
            or pulse.get("active_jobs") != 0
            or pulse.get("local_draining")
        ):
            return "maintenance_required"
        if not await db.scalar(
            text("""SELECT reservations=0 AND diagnostic_id IS NULL
            FROM judge_router_capacity WHERE node_id=:id"""),
            {"id": node.node_id},
        ):
            return "cleanup_pending"
    return None


async def issue_command(db, admin: NodeAdministrator, node_id, body: RequestCommand):
    node = await _locked(db, node_id)
    actor = await admin.authorize(db)
    if not node:
        raise NodeConflict
    if node.control_version != 2:
        audit_event(
            db,
            node,
            actor,
            "command_rejected",
            body.request_id,
            operation=body.action,
            code="unsupported",
        )
        await db.commit()
        raise NodeConflict
    now = await db.scalar(select(func.clock_timestamp()))
    s = await db.get(JudgeNodeSession, (node_id, node.session_epoch))
    old = await db.get(Command, body.request_id)
    latest = await _current(db, node, now)
    reason = safe_reason(body.reason)
    cleanup = body.cleanup.model_dump(mode="json") if body.cleanup else None

    async def reject(code, invalid=False):
        audit_event(
            db,
            node,
            actor,
            "command_rejected",
            body.request_id,
            operation=body.action,
            code=code,
            reason=reason,
            revision=body.expected_revision,
            epoch=body.session_epoch,
        )
        await db.commit()
        if invalid:
            raise UnauthorizedConfiguration
        raise NodeConflict

    if old:
        if (
            node.session_epoch != body.session_epoch
            or old.node_id != node_id
            or old.actor_id != actor
            or old.reason != reason
            or old.session_epoch != body.session_epoch
            or old.command["policy_revision"] != body.expected_revision
            or old.command["action"] != body.action
            or old.command["language"] != body.language
            or old.command["cleanup"] != cleanup
            or old.expected_expiry != body.expected_expiry
        ):
            await reject("id_conflict")
        await _refresh(db, node, old, now)
        _event(db, node, old, "command_replay", after=old.status)
        await db.commit()
        return old, False
    if not reason:
        await reject("invalid_reason", True)
    if node.session_epoch != body.session_epoch or node.policy_revision != body.expected_revision:
        await reject("policy_conflict")
    if latest and latest.status in OPEN:
        await reject("busy")
    if body.cleanup:
        b = body.cleanup.binding
        if (
            node.desired_mode == "online"
            or b.worker_id != node_id
            or not await db.scalar(
                select(JudgeAttempt.id).where(
                    JudgeAttempt.id == b.attempt_id,
                    JudgeAttempt.worker_id == node_id,
                    JudgeAttempt.evaluation_id == b.evaluation_id,
                    JudgeAttempt.session_epoch == body.cleanup.attempt_epoch,
                    JudgeAttempt.fencing_version == b.fencing_version,
                    JudgeAttempt.cleanup_complete.is_not(True),
                    JudgeAttempt.expires_at == body.expected_expiry,
                )
            )
        ):
            await reject("target_changed")
    else:
        problem = await _eligible(db, node, s, now, body.action, body.language)
        if problem:
            await reject(problem, problem == "unsupported")
        if latest and now - latest.created_at < timedelta(seconds=2):
            await reject("rate_limited")
    expiry = now + timedelta(seconds=60)
    command = NodeCommand(
        control_version=2,
        command_id=body.request_id,
        command_seq=latest.command_seq + 1 if latest else 1,
        node_id=node_id,
        session_epoch=node.session_epoch,
        policy_revision=node.policy_revision,
        expires_at_ms=int(expiry.timestamp() * 1000),
        action=body.action,
        language=body.language,
        cleanup=body.cleanup,
        health_revision=None,
    )
    row = Command(
        command_id=command.command_id,
        node_id=node_id,
        actor_id=actor,
        reason=reason,
        session_epoch=node.session_epoch,
        command_seq=command.command_seq,
        command=command.model_dump(mode="json"),
        created_at=now,
        updated_at=now,
        expires_at=expiry,
        expected_expiry=body.expected_expiry,
        status="accepted",
    )
    db.add(row)
    _event(
        db, node, row, "command_accepted", after="accepted", language=body.language, cleanup=cleanup
    )
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise NodeConflict from None
    return row, True


async def deliver(db, node, s, now, received=0):
    if not s.snapshot.get("supported_actions"):
        return None
    row = await _current(db, node, now)
    if not row or row.status not in ("accepted", "delivered") or row.command_seq <= received:
        return None
    command = NodeCommand.model_validate(row.command)
    if command.action == "force_cleanup":
        return None
    problem = await _eligible(db, node, s, now, command.action, command.language)
    if problem:
        _change(db, node, row, "rejected", now, problem)
        return None
    if row.status == "accepted":
        _change(db, node, row, "delivered", now)
    return command


async def _worker(db, node_id, token, epoch, instance):
    digest = token_digest(token)
    node = await _locked(db, node_id)
    if not node or not digest or not hmac.compare_digest(node.token_hash, digest):
        raise NodeRejected
    now = await db.scalar(select(func.clock_timestamp()))
    s = await db.get(JudgeNodeSession, (node_id, node.session_epoch))
    if not s or s.instance_id != instance or s.epoch != epoch or not _connected(node, s, now):
        audit_event(db, node, None, "control_rejected", None, epoch=epoch, code="stale_session")
        await db.commit()
        raise NodeConflict
    return node, s, now


async def poll_command(db, node_id, token, body, key, first, last):
    node, s, now = await _worker(db, node_id, token, body.session_epoch, body.instance_id)
    if first:
        if s.poll_until and s.poll_until > now:
            raise NodeConflict
        s.poll_id = key
        s.poll_until = now + timedelta(milliseconds=body.wait_ms + 1000)
    elif s.poll_id != key:
        raise NodeConflict
    command = await deliver(db, node, s, now, body.received_seq)
    if command or last:
        s.poll_id = s.poll_until = None
    await db.commit()
    return command


async def record_receipt(db, node_id, token, instance, receipt: NodeReceipt):
    node, s, now = await _worker(db, node_id, token, receipt.session_epoch, instance)
    row = await db.get(Command, receipt.command_id)
    if row:
        command = NodeCommand.model_validate(row.command)
    if (
        not row
        or row.node_id != node_id
        or receipt.executor != "worker"
        or any(
            getattr(receipt, k) != getattr(command, k)
            for k in ("node_id", "session_epoch", "policy_revision", "command_seq", "action")
        )
    ):
        audit_event(db, node, None, "receipt_rejected", receipt.command_id, code="binding_conflict")
        await db.commit()
        raise NodeConflict
    await _refresh(db, node, row, now)
    result = receipt.diagnostic
    diagnostic = result.model_dump(mode="json") if result else None
    status = receipt.status
    if (
        status in ("succeeded", "failed", "running", "rejected")
        and row.status == status
        and row.diagnostic == diagnostic
    ):
        _event(db, node, row, "receipt_replay", after=row.status)
        await db.commit()
        # Only the first successful running transition is an execution permit.
        if status == "running":
            raise NodeConflict
        return
    permitted = (row.status == "delivered" and status in ("running", "rejected")) or (
        row.status == "running" and status in ("succeeded", "failed", "rejected")
    )
    if status == "running" and await _eligible(db, node, s, now, command.action, command.language):
        permitted = False
    if result and result.language != command.language:
        permitted = False
    if (
        status == "succeeded"
        and command.action in EXCLUSIVE
        and (
            not row.stopped_at
            or result.image_matches is not True
            or (command.action == "sandbox_smoke" and result.stage != "run")
        )
    ):
        permitted = False
    if not permitted:
        _event(db, node, row, "receipt_rejected", before=row.status, code="invalid_transition")
        await db.commit()
        raise NodeConflict
    row.diagnostic = diagnostic
    _change(db, node, row, status, now, result.error_code if result else None)
    await db.commit()


async def coordinator_result(db, node_id, command, accepted):
    node = await _locked(db, node_id)
    row = await db.get(Command, command.command_id)
    now = await db.scalar(select(func.clock_timestamp()))
    if command.action == "force_cleanup":
        if accepted is False and not row.cleanup_requested_at and row.status == "accepted":
            _change(db, node, row, "rejected", now, "target_changed")
        else:
            await _refresh(db, node, row, now)
        actor = row.actor_id
    else:
        actor = await db.scalar(
            select(JudgeNodeAudit.actor_id).where(
                JudgeNodeAudit.action == "reset_circuit",
                JudgeNodeAudit.request_id == command.command_id,
            )
        )
    audit_event(
        db,
        node,
        actor,
        "coordinator_result",
        command.command_id,
        operation=command.action,
        revision=command.policy_revision,
        epoch=command.session_epoch,
        code={True: "applied", False: "conflict", None: "unknown"}[accepted],
    )
    await db.commit()


async def _view(db, node, row, now):
    await _refresh(db, node, row, now)
    config = row.command["action"] == "config_summary" and row.status == "succeeded"
    session = await db.get(JudgeNodeSession, (node.node_id, row.session_epoch)) if config else None
    return CommandView(
        command=row.command,
        status=row.status,
        diagnostic=row.diagnostic,
        started_at=row.started_at,
        stopped_at=row.stopped_at,
        cleanup_requested_at=row.cleanup_requested_at,
        updated_at=row.updated_at,
        configuration=session.snapshot if config else None,
        template=node.resource_template["capabilities"] if config else None,
        worker_version=session.worker_version if config else None,
    )


async def command_views(db, node_id, command_id=None):
    node = await _locked(db, node_id)
    if not node:
        raise NodeConflict
    now = await db.scalar(select(func.clock_timestamp()))
    query = select(Command).where(Command.node_id == node_id)
    if command_id:
        query = query.where(Command.command_id == command_id)
    rows = await db.scalars(query.order_by(Command.created_at.desc()).limit(20))
    views = [await _view(db, node, r, now) for r in rows]
    await db.commit()
    return now, views


async def node_snapshot(db, node_id, offset):
    commands_sampled_at, commands = await command_views(db, node_id)
    cluster = await shadow_cluster(db, node_id, offset)
    if not cluster.nodes:
        raise NodeConflict
    outstanding = await db.execute(
        text("""
        SELECT jsonb_build_object('attempt_epoch',session_epoch,'binding',jsonb_build_object(
            'attempt_id',id,'worker_id',worker_id,'evaluation_id',evaluation_id,
            'fencing_version',fencing_version)) AS target,
            expires_at,stage,last_renew_at,revoked_at,reserved_cpu_millicores,reserved_memory_bytes
        FROM judge_attempts WHERE worker_id=:node AND session_epoch IS NOT NULL
          AND cleanup_complete IS DISTINCT FROM TRUE ORDER BY created_at LIMIT 64"""),
        {"node": node_id},
    )
    rtt = await db.scalar(
        text("""SELECT floor(extract(epoch FROM ack_at-granted_at)*1000)::bigint
        FROM judge_attempts WHERE worker_id=:node AND session_epoch=:epoch AND ack_at IS NOT NULL
        AND granted_at IS NOT NULL AND health_event='clean' AND health_at>now()-interval '1 hour'
        ORDER BY health_at DESC LIMIT 1"""),
        {"node": node_id, "epoch": cluster.nodes[0].session_epoch},
    )
    return NodeSnapshot(
        **cluster.model_dump(),
        commands_sampled_at=commands_sampled_at,
        commands=commands,
        outstanding=list(outstanding.mappings()),
        control_rtt_ms=rtt,
    )


async def audit_log(db, node_id, request_id, offset):
    q = select(JudgeNodeAudit).where(JudgeNodeAudit.node_id == node_id)
    if request_id:
        q = q.where(JudgeNodeAudit.request_id == request_id)
    rows = await db.scalars(
        q.order_by(JudgeNodeAudit.created_at.desc(), JudgeNodeAudit.id).offset(offset).limit(40)
    )
    entries = []
    for row in rows:
        d = row.details or {}
        request = d.get("request", {})

        def state(value):
            return value.get("desired_mode") if isinstance(value, dict) else value

        entries.append(
            AuditEntry(
                created_at=row.created_at,
                request_id=row.request_id,
                actor_id=row.actor_id,
                epoch=row.epoch,
                action=row.action,
                operation=d.get("operation"),
                reason=safe_reason(d.get("reason", request.get("reason"))) or None,
                revision=d.get(
                    "revision",
                    d.get(
                        "policy_revision",
                        request.get("expected_revision", request.get("policy_revision")),
                    ),
                ),
                before=state(d.get("before")),
                after=state(d.get("after")),
                code=d.get("code"),
            )
        )
    return entries


async def invalid_command(db, node_id, admin: NodeAdministrator, request_id=None):
    if node := await _locked(db, node_id):
        actor = await admin.authorize(db)
        audit_event(
            db,
            node,
            actor,
            "command_rejected",
            request_id or uuid4(),
            code="invalid_request",
            revision=node.policy_revision,
        )
        await db.commit()
