"""Administrator projection of the coordinator's read-only judge snapshot."""

from typing import Annotated, Self

from pydantic import Field, StrictBool, model_validator

from kf_oj.contracts.judge_state import EvaluationState
from kf_oj.contracts.judging import Counter, FailureCode, Identifier, Version, WireModel

Slots = Annotated[int, Field(strict=True, ge=1, le=64)]
ResourceQuantity = Annotated[int, Field(strict=True, ge=1, le=(1 << 64) - 1)]


class JudgeBoundedCount(WireModel):
    count_capped: Annotated[int, Field(strict=True, ge=0, le=128)]
    truncated: StrictBool

    @model_validator(mode="after")
    def check_truncation(self) -> Self:
        if self.truncated and self.count_capped != 128:
            raise ValueError("truncated count must report its cap")
        return self


class JudgeCounters(WireModel):
    queued: JudgeBoundedCount
    in_flight: JudgeBoundedCount
    cleanup_unconfirmed: JudgeBoundedCount
    database_clock_unix_ms: Counter


class JudgeResourceBudget(WireModel):
    cpu_millicores: ResourceQuantity
    memory_bytes: ResourceQuantity


class JudgeWorkerStatus(WireModel):
    worker_id: Identifier
    slots: Slots
    task_cpu_millicores: ResourceQuantity
    resource_budget: JudgeResourceBudget | None
    outstanding: JudgeBoundedCount
    last_claimed_at_unix_ms: Counter | None


class JudgeRetry(WireModel):
    previous_worker_id: Identifier
    worker_id: Identifier
    attempt_number: Annotated[int, Field(strict=True, ge=2, le=5)]
    claimed_at_unix_ms: Counter
    evaluation_state: EvaluationState
    reason: FailureCode | None


class JudgeStatus(WireModel):
    schema_version: Version
    consumer_ready: StrictBool = False
    max_concurrent_jobs: Slots
    lease_seconds: Annotated[int, Field(strict=True, ge=5, le=300)]
    counters: JudgeCounters
    workers: Annotated[tuple[JudgeWorkerStatus, ...], Field(min_length=1, max_length=64)]
    recent_retries: Annotated[tuple[JudgeRetry, ...], Field(max_length=20)]
    retries_truncated: StrictBool
