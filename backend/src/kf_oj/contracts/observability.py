"""Read-only administrator projections for operational data."""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, computed_field

from kf_oj.contracts.judging import WireModel
from kf_oj.contracts.problem_maintenance import MaintenanceAuditEvent

LogLevel = Literal["ALL", "INFO", "WARNING", "ERROR"]


class TokenTotals(WireModel):
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    total_tokens: int
    run_count: int
    provider_request_count: int

    @computed_field
    @property
    def cache_hit_rate(self) -> float | None:
        return self.cached_input_tokens / self.input_tokens if self.input_tokens > 0 else None


class TokenSummary(TokenTotals):
    failed_count: int
    succeeded_count: int
    reported_run_count: int


class TokenDay(TokenTotals):
    date: date


class TokenBreakdown(TokenTotals):
    name: str | None


class RecentTokenRun(WireModel):
    id: UUID
    created_at: datetime
    account_id: UUID
    provider_request_count: int
    purpose: str
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    status: str


class TokenUsageReport(WireModel):
    summary: TokenSummary
    daily: tuple[TokenDay, ...]
    by_purpose: tuple[TokenBreakdown, ...]
    by_model: tuple[TokenBreakdown, ...]
    recent_runs: tuple[RecentTokenRun, ...]


class RedisMetrics(WireModel):
    connected: bool
    status: Literal["disabled", "connected", "degraded"]
    keyspace_hits: int | None = None
    keyspace_misses: int | None = None
    hit_rate: float | None = None
    used_memory_bytes: int | None = None
    maxmemory_bytes: int | None = None
    evicted_keys: int | None = None
    connected_clients: int | None = None
    uptime_seconds: int | None = None


class ApplicationLogEntry(WireModel):
    timestamp: datetime
    level: str
    logger: str
    message: str


class ApplicationLogs(WireModel):
    source: Literal["app"]
    error_count_24h: int = Field(
        description="Errors retained by this process in the last 24h. Not a durable total."
    )
    entries: tuple[ApplicationLogEntry, ...]


class AuditLogs(WireModel):
    source: Literal["audit"]
    error_count_24h: int = Field(
        description="Errors retained by this process in the last 24h. Not a durable total."
    )
    entries: tuple[MaintenanceAuditEvent, ...]
    next_before: str | None
