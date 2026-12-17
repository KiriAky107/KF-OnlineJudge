"""Administrator inputs and session-bound capacity projections."""

from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from .judge_control import Languages, Mode, NodePulse, Slots, Tags, Weight, WorkerCapabilities
from .judge_nodes import Label, NodeStatus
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
    failures: int
    health_score: float
    desired_mode: Mode
    status: NodeStatus
    blocked_by: (
        Literal[
            "circuit_open",
            "probe_busy",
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
