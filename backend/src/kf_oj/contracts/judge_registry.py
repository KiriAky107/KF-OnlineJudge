"""Administrator inputs and read-only shadow projections."""

from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from .judge_control import Mode, NodePulse, Tags, Weight, WorkerCapabilities
from .judge_nodes import Label, NodeStatus
from .judging import Identifier, WireModel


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


class ShadowNode(WireModel):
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
    tags: Tags
    desired_mode: Mode
    status: NodeStatus
    blocked_by: (
        Literal[
            "stale",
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


class ShadowCluster(WireModel):
    mode: Literal["shadow"] = "shadow"
    sampled_at: datetime
    ready_slots: int
    free_slots: int
    nodes: list[ShadowNode]
    recent_faults: list[NodeFault]
