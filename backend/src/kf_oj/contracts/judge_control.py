"""Control plane v2. Independent of the execution manifest generation."""

import hashlib
import json
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BeforeValidator, Field, StrictBool, model_validator

from . import judging as v1
from . import judging_v2 as v2
from .judge_nodes import Label, Language, NodeStatus
from .judging import Counter, Digest, Identifier, Measurement, WireModel

Version = Annotated[Literal[2], BeforeValidator(v1.integer_version)]
Slots = Annotated[int, Field(strict=True, ge=1, le=64)]
Weight = Annotated[int, Field(strict=True, ge=10, le=200)]
Load = Annotated[int, Field(strict=True, ge=0, le=64)]
Percent = Annotated[int, Field(strict=True, ge=0, le=100)]
Mode = Literal["online", "drain", "maintenance", "disabled"]
Action = Literal[
    "factory_health",
    "runtime_mount",
    "sandbox_smoke",
    "config_summary",
    "reset_circuit",
    "force_cleanup",
]


def unique(values):
    if len(set(values)) != len(values):
        raise ValueError("duplicate capability")
    return values


Tags = Annotated[list[Label], Field(max_length=16), AfterValidator(unique)]
Languages = Annotated[list[Language], Field(max_length=4), AfterValidator(unique)]


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


class Control(WireModel):
    control_version: Version


class ResourceBudget(WireModel):
    cpu_millicores: Counter
    memory_bytes: Counter


class WorkerCapabilities(WireModel):
    capacity_slots: Slots
    factory_max_runs: int = Field(strict=True, ge=1, le=32)
    task_cpu_millicores: Counter
    resource_budget: ResourceBudget
    admission: v2.NodeAdmission
    manifest_versions: list[Annotated[Literal[1, 2], BeforeValidator(v1.integer_version)]] = Field(
        min_length=1, max_length=2
    )
    supported_languages: Languages
    checker_modes: list[Literal["spj", "interactive"]] = Field(max_length=2)
    supported_actions: Annotated[
        list[Literal["factory_health", "runtime_mount", "sandbox_smoke", "config_summary"]],
        Field(max_length=4),
        AfterValidator(unique),
    ] = Field(default_factory=list)
    file_io: StrictBool
    factory_config_digest: Digest
    runtime_catalog_digest: Digest

    @property
    def policies(self):
        if isinstance(self.admission, v2.AdmissionRegistry):
            return self.admission.legacy, self.admission.multi_runtime
        if isinstance(self.admission, v1.AdmissionPolicy):
            return self.admission, None
        return None, self.admission

    @model_validator(mode="after")
    def consistent(self) -> Self:
        legacy, multi = self.policies
        languages = {"c17", "cpp20"} if legacy else set()
        if multi:
            languages.update(c.language.value for c in multi.capabilities)
        if (
            self.capacity_slots > (legacy or multi).max_concurrent_jobs
            or self.task_cpu_millicores > self.resource_budget.cpu_millicores
            or sorted(self.manifest_versions) != [i for i, p in enumerate(self.policies, 1) if p]
            or set(self.supported_languages) != languages
            or sorted(self.checker_modes) != sorted(multi.checker_modes if multi else [])
            or (self.file_io and not multi)
        ):
            raise ValueError("inconsistent worker capabilities")
        return self

    def validate_budget(self) -> None:
        # Historical snapshots remain readable even when no longer eligible for dispatch.
        legacy, multi = self.policies
        stages = ([legacy] if legacy else []) + (list(multi.capabilities) if multi else [])
        if any(
            max(c.compile_ceiling.memory_bytes, c.run_ceiling.memory_bytes)
            > self.resource_budget.memory_bytes
            for c in stages
        ):
            raise ValueError("worker budget cannot fit the admitted single-job memory ceiling")
        if "interactive" in self.checker_modes and (
            self.factory_max_runs < 2
            or self.task_cpu_millicores * 2 > self.resource_budget.cpu_millicores
        ):
            raise ValueError("interactive mode requires two helpers and two CPU quotas")

    def snapshot(self) -> dict:
        data = self.model_dump(mode="json")
        for key in (
            "manifest_versions",
            "supported_languages",
            "checker_modes",
            "supported_actions",
        ):
            data[key].sort()
        policy = data["admission"]
        multi = policy.get("multi_runtime", policy)
        if multi and "capabilities" in multi:
            multi["capabilities"].sort(key=lambda cap: cap["language"])
            if "checker_modes" in multi:
                multi["checker_modes"].sort()
        return data

    def digest(self) -> str:
        return hashlib.sha256(canonical(self.snapshot())).hexdigest()


class NodeRegister(Control):
    auth_mode: Literal["enroll", "resume"]
    new_token_hash: Digest | None = Field(default=None, repr=False, exclude_if=lambda v: v is None)
    registration_id: Identifier
    worker_id: Identifier
    instance_id: Identifier
    previous_epoch: Measurement
    hostname: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,252}$")
    region: Label
    worker_version: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}$")
    capabilities: WorkerCapabilities
    tags: Tags
    requested_weight: Weight = 100

    @model_validator(mode="after")
    def valid_auth(self) -> Self:
        self.capabilities.validate_budget()
        if self.auth_mode == "enroll":
            if not self.new_token_hash or self.previous_epoch:
                raise ValueError("invalid enrollment")
        elif "new_token_hash" in self.model_fields_set:
            raise ValueError("resume cannot replace credentials")
        return self


class RegistrationRetryMismatch(Control):
    """Authenticated refusal of a new registration. No new session was committed."""

    node_id: Identifier
    registration_id: Identifier
    instance_id: Identifier
    previous_epoch: Measurement
    required_retries: int = Field(strict=True, ge=1, le=3)


class RegistrationExpired(Control):
    """Exact, authenticated replay of the current registration after its TTL."""

    node_id: Identifier
    registration_id: Identifier
    instance_id: Identifier
    session_epoch: Counter


class PolicyBinding(Control):
    node_id: Identifier
    session_epoch: Counter
    policy_revision: Counter


class NodeRegistered(PolicyBinding):
    instance_id: Identifier
    capability_digest: Digest
    status: NodeStatus
    heartbeat_interval_ms: Counter
    heartbeat_ttl_ms: Counter
    server_time_ms: Counter

    @model_validator(mode="after")
    def intervals(self) -> Self:
        if self.heartbeat_interval_ms >= self.heartbeat_ttl_ms:
            raise ValueError("invalid heartbeat interval")
        return self


class NodePolicy(PolicyBinding):
    desired_mode: Mode
    weight: Weight
    max_concurrency: Slots
    tags: Tags
    workload: Literal["any", "contest_only", "daily_only"]
    allowed_languages: Languages


class NodePulse(Control):
    instance_id: Identifier
    session_epoch: Counter
    heartbeat_seq: Counter
    capability_digest: Digest
    ready: StrictBool
    pull_enabled: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    local_draining: StrictBool
    active_jobs: Load
    idle_slots: Load
    applied_policy_revision: Measurement
    heartbeat_rtt_ms: Measurement | None
    cpu_usage_pct: Percent | None
    cache_hit_pct: Percent | None
    memory_used_mb: Measurement | None
    memory_total_mb: Counter | None
    disk_free_mb: Measurement | None

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if self.active_jobs + self.idle_slots > 64 or (
            self.memory_used_mb is not None
            and self.memory_total_mb is not None
            and self.memory_used_mb > self.memory_total_mb
        ):
            raise ValueError("invalid telemetry")
        return self


class RouterPull(Control):
    instance_id: Identifier
    capability_digest: Digest
    applied_policy_revision: Counter
    slot_index: int = Field(strict=True, ge=0, lt=64)
    claim_request_id: Identifier
    wait_ms: int = Field(strict=True, ge=0, le=500)


class RouterAbandon(Control):
    """Revoke an acknowledged grant before the first stage. No stop proof."""

    binding: v1.LeaseBinding
    reason: Literal["manifest_unavailable", "admission_rejected"]


class RouterReconcile(Control):
    instance_id: Identifier
    claim_request_id: Identifier


class RouterReconciled(RouterReconcile):
    state: Literal["committed", "unknown", "closed"]
    binding: v1.LeaseBinding | None

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if (self.state == "committed") != (self.binding is not None):
            raise ValueError("only committed pulls have a current binding")
        return self


class RouteMemory(Control):
    """One stage comparison only. The trusted policy supplies the actual ceiling."""

    stage: Literal["compile", "run", "checker"]
    required_bytes: Counter
    ceiling_bytes: Counter
    fits: StrictBool

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if self.fits != (self.required_bytes <= self.ceiling_bytes):
            raise ValueError("incorrect memory comparison")
        return self


class CommandBinding(PolicyBinding):
    command_id: Identifier
    command_seq: Counter
    action: Action


class CleanupTarget(WireModel):
    binding: v1.LeaseBinding
    attempt_epoch: Counter


class NodeCommand(CommandBinding):
    expires_at_ms: Counter
    language: Language | None
    health_revision: Counter | None
    cleanup: CleanupTarget | None

    @model_validator(mode="after")
    def parameters(self) -> Self:
        if (
            (self.language is not None) != (self.action in ("runtime_mount", "sandbox_smoke"))
            or (self.health_revision is not None) != (self.action == "reset_circuit")
            or (self.cleanup is not None) != (self.action == "force_cleanup")
            or (
                self.cleanup
                and (
                    self.cleanup.binding.worker_id != self.node_id
                    or self.cleanup.attempt_epoch > self.session_epoch
                )
            )
        ):
            raise ValueError("invalid action parameters")
        return self


class PulseReply(Control):
    policy: NodePolicy
    status: NodeStatus
    server_time_ms: Counter
    reregister: StrictBool
    command: NodeCommand | None = Field(default=None, exclude_if=lambda value: value is None)


class ControlPoll(Control):
    instance_id: Identifier
    session_epoch: Counter
    received_seq: Measurement
    wait_ms: int = Field(strict=True, ge=0, le=4000)


class DiagnosticStop(Control):
    command: NodeCommand
    factory_config_digest: Digest
    cleanup_complete: StrictBool

    @model_validator(mode="after")
    def exclusive(self) -> Self:
        if self.command.action not in ("sandbox_smoke", "runtime_mount"):
            raise ValueError("exclusive probe required")
        return self


class NodeDiagnostic(Control):
    stage: Literal["factory", "mount", "compile", "run", "cleanup", "config", "circuit"]
    elapsed_ms: Measurement
    error_code: (
        Literal[
            "unavailable",
            "timeout",
            "identity_mismatch",
            "isolation_failed",
            "cleanup_pending",
            "policy_conflict",
        ]
        | None
    )
    language: Language | None
    image_matches: StrictBool | None
    remaining_requests: Measurement | None
    remaining_lifetime_seconds: Measurement | None


class NodeReceipt(CommandBinding):
    executor: Literal["worker", "coordinator"]
    status: Literal[
        "accepted", "delivered", "running", "succeeded", "failed", "rejected", "expired", "unknown"
    ]
    diagnostic: NodeDiagnostic | None

    @model_validator(mode="after")
    def consistent(self) -> Self:
        coordinator = self.action in ("reset_circuit", "force_cleanup")
        result = self.diagnostic
        if (
            coordinator != (self.executor == "coordinator")
            or (self.status in ("succeeded", "failed")) != (result is not None)
            or (
                result
                and (
                    (result.error_code is None) != (self.status == "succeeded")
                    or result.stage
                    not in {
                        "factory_health": ("factory",),
                        "runtime_mount": ("mount",),
                        "sandbox_smoke": ("compile", "run", "cleanup"),
                        "config_summary": ("config",),
                        "reset_circuit": ("circuit",),
                        "force_cleanup": ("cleanup",),
                    }[self.action]
                )
            )
        ):
            raise ValueError("invalid command receipt")
        return self


CONTROL_MODELS = {
    "judge-control-poll": ControlPoll,
    "judge-diagnostic-stop": DiagnosticStop,
    "judge-node-register": NodeRegister,
    "judge-node-registered": NodeRegistered,
    "judge-registration-expired": RegistrationExpired,
    "judge-registration-retry-mismatch": RegistrationRetryMismatch,
    "judge-router-abandon": RouterAbandon,
    "judge-node-pulse": NodePulse,
    "judge-node-pulse-reply": PulseReply,
    "judge-node-policy": NodePolicy,
    "judge-router-pull": RouterPull,
    "judge-router-reconcile": RouterReconcile,
    "judge-router-reconciled": RouterReconciled,
    "judge-route-memory": RouteMemory,
    "judge-node-command": NodeCommand,
    "judge-node-diagnostic": NodeDiagnostic,
    "judge-node-receipt": NodeReceipt,
}
