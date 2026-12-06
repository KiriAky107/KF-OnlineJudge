"""Managed node telemetry and administration. Tokens never appear in node listings."""

from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

NodeStatus = Literal["online", "draining", "offline", "disabled"]
Language = Literal["c17", "cpp20", "python313", "java21"]
Label = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")]
Slots = Annotated[int, Field(ge=1, le=64)]


class NodeCapabilities(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tags: list[Label] = Field(default_factory=list, max_length=16)
    file_io: bool = False
    manifest_versions: list[Literal[1, 2]] = Field(default_factory=lambda: [1, 2], max_length=2)
    ready: bool = False
    disk_free_mb: int | None = Field(default=None, ge=0, le=2**53 - 1)
    cache_hit_pct: float | None = Field(default=None, ge=0, le=100)
    worker_slots: Slots | None = None


class NodeHeartbeat(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_concurrency: Slots
    active_jobs: int = Field(ge=0, le=64)
    cpu_usage_pct: float | None = Field(default=None, ge=0, le=100)
    memory_used_mb: int | None = Field(default=None, ge=0, le=2**53 - 1)
    memory_total_mb: int | None = Field(default=None, gt=0, le=2**53 - 1)
    supported_languages: list[Language] = Field(min_length=1, max_length=4)
    supports_spj: bool
    supports_interactive: bool
    capabilities: NodeCapabilities
    version: str = Field(min_length=1, max_length=64)
    draining: bool = False

    @model_validator(mode="after")
    def validate_load(self) -> Self:
        if self.active_jobs > self.max_concurrency or (
            self.memory_used_mb is not None
            and self.memory_total_mb is not None
            and self.memory_used_mb > self.memory_total_mb
        ):
            raise ValueError("invalid node load")
        return self


class NodeHeartbeatReply(BaseModel):
    status: NodeStatus


class CreateJudgeNode(BaseModel):
    display_name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)
    ]
    max_concurrency: Slots


class JudgeNodeView(BaseModel):
    node_id: UUID
    display_name: str
    status: NodeStatus
    max_concurrency: Slots
    active_jobs: int
    cpu_usage_pct: float | None
    memory_used_mb: int | None
    memory_total_mb: int | None
    supported_languages: list[Language]
    supports_spj: bool
    supports_interactive: bool
    capabilities: NodeCapabilities
    last_heartbeat_at: datetime | None
    version: str | None


class JudgeNodeToken(BaseModel):
    node_id: UUID
    node_token: str


class JudgeNodeAction(BaseModel):
    action: Literal["drain", "enable", "disable", "rotate"]


class JudgeQueueDepth(BaseModel):
    realtime: int = 0
    contest: int = 0
    normal: int = 0
    rejudge: int = 0


class JudgeDispatchStatus(BaseModel):
    rejudge_throttled: bool
    waiting_for_retry: int
    retries_last_hour: int
    dead_letters_last_hour: int
    wait_p50_ms: int | None
    wait_p95_ms: int | None
    mean_judge_ms: int | None
    retry_rate: float | None


class JudgeClusterView(BaseModel):
    nodes: list[JudgeNodeView]
    online_nodes: int
    total_slots: int
    active_jobs: int
    queue_depth: JudgeQueueDepth
    dispatch: JudgeDispatchStatus
