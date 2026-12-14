"""Live, read-only administrator telemetry."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import Field

from kf_oj.api.admin_dependencies import administrator_reader
from kf_oj.contracts.observability import (
    ApplicationLogs,
    AuditLogs,
    LogLevel,
    RedisMetrics,
    TokenUsageReport,
)
from kf_oj.contracts.problem_maintenance import AuditAction
from kf_oj.modules.identity.public import AdministrationDenied, Principal
from kf_oj.modules.learning.public import token_usage

router = APIRouter(
    prefix="/admin/observability",
    tags=["admin-observability"],
    responses={
        401: {"description": "Active session required"},
        403: {"description": "Administrator required"},
    },
)
Reader = Annotated[Principal, Depends(administrator_reader)]
ERROR_LEVELS = {"ERROR", "CRITICAL"}


@router.get("/tokens")
async def tokens(
    request: Request, principal: Reader, days: Annotated[int, Query(ge=1, le=90)] = 7
) -> TokenUsageReport:
    """Group model attempts in a rolling window using UTC dates and recorded usage."""
    sessions = getattr(request.app.state, "sessions", None)
    if sessions is None:
        raise HTTPException(503, "token usage unavailable")
    return await token_usage(sessions, days)


@router.get("/cache")
async def cache(request: Request, principal: Reader) -> RedisMetrics:
    """Read counters from the configured Redis server."""
    return await request.app.state.redis.metrics()


@router.get("/logs")
async def logs(
    request: Request,
    principal: Reader,
    source: Literal["app", "audit"] = "app",
    level: LogLevel = "ALL",
    q: Annotated[str, Query(max_length=160)] = "",
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
    before: Annotated[str | None, Query(max_length=100)] = None,
    action: AuditAction | None = None,
) -> Annotated[ApplicationLogs | AuditLogs, Field(discriminator="source")]:
    """Read safe application events or append-only administrator audit records."""
    entries = request.app.state.application_logs.snapshot()
    cutoff = datetime.now(UTC) - timedelta(hours=24)
    error_count = sum(
        entry.level in ERROR_LEVELS and entry.timestamp >= cutoff for entry in entries
    )
    keyword = q.strip()
    if source == "audit":
        audit = getattr(request.app.state, "maintenance_audit", None)
        if audit is None:
            raise HTTPException(503, "audit records unavailable")
        try:
            page = await audit.page(
                principal, limit=limit, action=action, keyword=keyword, before=before
            )
        except AdministrationDenied:
            raise HTTPException(403, "administrator required") from None
        except ValueError:
            raise HTTPException(422, "invalid audit cursor") from None
        return AuditLogs(
            source="audit",
            error_count_24h=error_count,
            entries=page.items,
            next_before=page.next_before,
        )

    keyword = keyword.casefold()
    levels = ERROR_LEVELS if level == "ERROR" else {level}
    return ApplicationLogs(
        source="app",
        error_count_24h=error_count,
        entries=tuple(
            entry
            for entry in entries
            if (level == "ALL" or entry.level in levels)
            and (keyword in entry.message.casefold() or keyword in entry.logger.casefold())
        )[:limit],
    )
