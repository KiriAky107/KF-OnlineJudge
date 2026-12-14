"""Aggregate durable model attempts using only recorded provider usage."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import BigInteger, Date, cast, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from kf_oj.contracts.observability import (
    RecentTokenRun,
    TokenBreakdown,
    TokenDay,
    TokenSummary,
    TokenUsageReport,
)
from kf_oj.modules.learning.agent_models import (
    AgentCheckpointRow,
    AgentModelAttemptRow,
    AgentRunRow,
    AgentSessionRow,
    AgentStepRow,
)

TOKEN_FIELDS = ("input_tokens", "output_tokens", "total_tokens")
USAGE_FIELDS = (*TOKEN_FIELDS, "cached_input_tokens")
COUNT_FIELDS = (
    "run_count",
    "provider_request_count",
    "failed_count",
    "succeeded_count",
    "reported_run_count",
)


async def token_usage(sessions: async_sessionmaker[AsyncSession], days: int) -> TokenUsageReport:
    now = datetime.now(UTC)
    start = now - timedelta(days=days)
    attempt = AgentModelAttemptRow
    run = AgentRunRow
    runs = (
        select(
            run.id,
            run.created_at,
            AgentSessionRow.owner_id.label("account_id"),
            attempt.started_at,
            attempt.provider_requests.label("provider_request_count"),
            AgentSessionRow.purpose,
            run.state.label("status"),
            *(
                cast(attempt.reported_usage[name].astext, BigInteger).label(name)
                for name in USAGE_FIELDS
            ),
        )
        .select_from(attempt)
        .join(run, run.id == attempt.run_id)
        .join(AgentSessionRow, AgentSessionRow.id == run.session_id)
        .where(attempt.started_at >= start, attempt.started_at <= now)
        .subquery()
    )
    counts = (
        *(func.coalesce(func.sum(runs.c[name]), 0).label(name) for name in USAGE_FIELDS),
        func.count().label("run_count"),
        func.sum(runs.c.provider_request_count).label("provider_request_count"),
    )
    day = cast(func.timezone("UTC", runs.c.started_at), Date).label("date")
    model_name = (
        select(AgentCheckpointRow.output["model"].astext)
        .join(AgentStepRow, AgentStepRow.id == AgentCheckpointRow.step_id)
        .where(AgentStepRow.run_id == runs.c.id, AgentStepRow.kind == "model")
        .order_by(AgentStepRow.sequence.desc())
        .limit(1)
        .correlate(runs)
        .scalar_subquery()
        .label("name")
    )
    async with sessions.begin() as db:
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        daily = (
            (
                await db.execute(
                    select(
                        day,
                        *counts,
                        func.count().filter(runs.c.status == "failed").label("failed_count"),
                        func.count().filter(runs.c.status == "succeeded").label("succeeded_count"),
                        func.count(runs.c.total_tokens).label("reported_run_count"),
                    ).group_by(day)
                )
            )
            .mappings()
            .all()
        )
        by_purpose = (
            (
                await db.execute(
                    select(runs.c.purpose.label("name"), *counts)
                    .group_by(runs.c.purpose)
                    .order_by(counts[2].desc(), runs.c.purpose)
                )
            )
            .mappings()
            .all()
        )
        by_model = (
            (
                await db.execute(
                    select(model_name, *counts).group_by("name").order_by(counts[2].desc(), "name")
                )
            )
            .mappings()
            .all()
        )
        recent = (
            (
                await db.execute(
                    select(
                        runs.c.id,
                        runs.c.created_at,
                        runs.c.account_id,
                        runs.c.purpose,
                        runs.c.provider_request_count,
                        *(runs.c[name] for name in TOKEN_FIELDS),
                        runs.c.status,
                    )
                    .order_by(runs.c.started_at.desc(), runs.c.id.desc())
                    .limit(20)
                )
            )
            .mappings()
            .all()
        )

    daily_by_date = {row["date"]: row for row in daily}
    days_in_window = (now.date() - start.date()).days + 1
    day_totals = []
    for offset in range(days_in_window):
        date = start.date() + timedelta(days=offset)
        row = daily_by_date.get(date)
        day_totals.append(
            TokenDay(
                date=date,
                **{
                    name: row[name] if row else 0
                    for name in (*USAGE_FIELDS, "run_count", "provider_request_count")
                },
            )
        )
    return TokenUsageReport(
        summary=TokenSummary(
            **{name: sum(row[name] for row in daily) for name in (*USAGE_FIELDS, *COUNT_FIELDS)}
        ),
        daily=tuple(day_totals),
        by_purpose=tuple(TokenBreakdown(**row) for row in by_purpose),
        by_model=tuple(TokenBreakdown(**row) for row in by_model),
        recent_runs=tuple(RecentTokenRun(**row) for row in recent),
    )
