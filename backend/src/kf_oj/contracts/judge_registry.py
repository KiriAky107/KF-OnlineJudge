"""Administrator inputs and session-bound capacity projections."""

from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from .judge_control import (
    CleanupTarget,
    Languages,
    Mode,
    NodeCommand,
    NodeDiagnostic,
    NodePulse,
    Slots,
    Tags,
    Weight,
    WorkerCapabilities,
)
from .judge_nodes import Label, Language, NodeStatus
from .judging import Counter, Identifier, WireModel


class EnrollmentTemplate(WireModel):
    region: Label
    worker_id: Identifier | None = None
    tags: Tags
    min_weight: Weight = 100
    max_weight: Weight = 100
    capabilities: WorkerCapabilities

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.min_weight > self.max_weight:
            raise ValueError("empty weight range")
        return self


class IssueEnrollment(WireModel):
    template: EnrollmentTemplate
    ttl_seconds: int = Field(default=600, strict=True, ge=1, le=600)


class EnrollmentTicket(WireModel):
    enrollment_id: UUID
    ticket: str = Field(repr=False)
    expires_at: datetime


class RoutingPolicy(WireModel):
    workload: Literal["any", "contest_only", "daily_only"]
    allowed_languages: Languages
    tags: Tags


Strategy = Literal["observe", "score", "fair", "immediate"]


class RouterAction(WireModel):
    request_id: Identifier
    reason: str = Field(min_length=1, max_length=200, pattern=r"^[^\x00-\x1f\x7f]+$")


class UpdateStrategy(RouterAction):
    expected_revision: Counter
    strategy: Strategy


class ResetCircuit(RouterAction):
    session_epoch: Counter
    policy_revision: Counter
    health_revision: Counter


class UpdateNodePolicy(RoutingPolicy):
    weight: Weight | None = None
    session_epoch: Counter
    expected_revision: Counter
    request_id: Identifier
    reason: str = Field(min_length=1, max_length=200, pattern=r"^[^\x00-\x1f\x7f]+$")
    desired_mode: Literal["online", "draining", "maintenance", "disabled"]
    max_concurrency: Slots


class ShadowNode(RoutingPolicy):
    safe_slots: int
    approved_tags: Tags
    free_helpers: int | None
    worker_id: UUID
    display_name: str
    hostname: str
    region: str
    worker_version: str
    session_epoch: int
    instance_id: UUID
    heartbeat_at: datetime | None
    heartbeat_age_ms: int | None
    telemetry: NodePulse | None
    capability_digest: str
    capacity_slots: int
    max_concurrency: int
    policy_revision: int
    weight: int
    min_weight: Weight
    max_weight: Weight
    health_revision: int
    circuit: Literal["open", "half_open", "closed"]
    open_until: datetime | None
    probe_busy: bool
    diagnostic_id: UUID | None
    failures: int
    health_score: float
    desired_mode: Mode
    status: NodeStatus
    blocked_by: (
        Literal[
            "circuit_open",
            "probe_busy",
            "diagnostic_busy",
            "stale",
            "shadow",
            "unconfigured",
            "disabled",
            "maintenance",
            "drain",
            "unconfirmed",
            "not_ready",
            "cleanup_pending",
            "invalidated",
        ]
        | None
    )
    ready_slots: int
    free_slots: int
    reservations: int
    inflight: int
    free_cpu_millicores: int | None
    free_memory_bytes: int | None
    capabilities: WorkerCapabilities


class NodeFault(WireModel):
    health_event: str | None
    worker_id: UUID
    attempt_id: UUID
    observed_at: datetime
    stage: str | None
    event: Literal["interrupted", "retry_scheduled", "revoked", "lease_expired"]
    cleanup_complete: bool | None


class GroupQueue(WireModel):
    group: str | None
    queued: int
    oldest_wait_seconds: int


class ShadowCluster(WireModel):
    strategy: Strategy
    router_revision: int
    groups: list[GroupQueue]
    mode: Literal["compat", "shadow", "dynamic"]
    sampled_at: datetime
    ready_slots: int
    free_slots: int
    nodes: list[ShadowNode]
    recent_faults: list[NodeFault]


class RequestCommand(RouterAction):
    session_epoch: Counter
    expected_revision: Counter
    action: Literal[
        "config_summary", "factory_health", "runtime_mount", "sandbox_smoke", "force_cleanup"
    ]
    language: Language | None = None
    cleanup: CleanupTarget | None = None
    confirm_cleanup: Literal[True] | None = None
    expected_expiry: datetime | None = None

    @field_validator("confirm_cleanup", mode="before")
    @classmethod
    def strict_confirmation(cls, value):
        if value is not None and value is not True:
            raise ValueError("explicit cleanup confirmation required")
        return value

    @model_validator(mode="after")
    def target(self) -> Self:
        cleanup = self.action == "force_cleanup"
        if self.expected_expiry and self.expected_expiry.tzinfo is None:
            raise ValueError("lease expiry must include time zone")
        if (self.language is not None) != (
            self.action in ("runtime_mount", "sandbox_smoke")
        ) or any(
            (value is not None) != cleanup
            for value in (self.cleanup, self.confirm_cleanup, self.expected_expiry)
        ):
            raise ValueError("invalid command parameters")
        return self


class CommandView(WireModel):
    command: NodeCommand
    status: Literal[
        "accepted", "delivered", "running", "succeeded", "failed", "rejected", "expired", "unknown"
    ]
    updated_at: datetime
    started_at: datetime | None
    stopped_at: datetime | None
    cleanup_requested_at: datetime | None
    diagnostic: NodeDiagnostic | None
    configuration: WorkerCapabilities | None
    template: WorkerCapabilities | None
    worker_version: str | None


class AuditEntry(WireModel):
    created_at: datetime
    request_id: UUID | None
    actor_id: UUID | None
    epoch: int | None
    action: str
    operation: str | None
    revision: int | None
    reason: str | None
    before: str | None
    after: str | None
    code: str | None


class ReservationView(WireModel):
    target: CleanupTarget
    expires_at: datetime
    stage: str | None
    last_renew_at: datetime | None
    revoked_at: datetime | None
    reserved_cpu_millicores: int
    reserved_memory_bytes: int


class NodeSnapshot(ShadowCluster):
    commands_sampled_at: datetime
    outstanding: list[ReservationView]
    control_rtt_ms: int | None
    commands: list[CommandView]
