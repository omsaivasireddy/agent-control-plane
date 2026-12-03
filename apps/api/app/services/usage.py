"""Persist and read gateway usage without committing.

Usage is written in the same transaction as the action outcome. The unique ``action_id`` and
``ON CONFLICT DO NOTHING`` make a late result idempotent: it cannot bill the same action twice.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.metrics import GATEWAY_CALLS, GATEWAY_COST, GATEWAY_TOKENS
from app.core.tooling import ToolUsage
from app.models.gateway_call import GatewayCall


@dataclass(frozen=True, slots=True)
class UsageTotals:
    calls: int
    cached_calls: int
    input_tokens: int
    output_tokens: int
    cost_micros: int
    unpriced_calls: int
    saved_cost_micros: int

    @property
    def cache_hit_rate(self) -> float:
        return self.cached_calls / self.calls if self.calls else 0.0


async def record_gateway_usage(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    action_id: uuid.UUID,
    run_id: uuid.UUID | None,
    usage: ToolUsage,
) -> bool:
    """Insert one usage row. Returns ``True`` only when the row was new.

    The return value is what makes budget billing safe: a late duplicate result loses the
    ``ON CONFLICT`` race, so it must not add cost to the tenant or run counters a second time.
    """
    statement = (
        pg_insert(GatewayCall)
        .values(
            tenant_id=tenant_id,
            action_id=action_id,
            run_id=run_id,
            provider=usage.provider,
            model=usage.model,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cost_micros=usage.cost_micros,
            saved_cost_micros=usage.saved_cost_micros,
            cached=usage.cached,
            attempts=usage.attempts,
            latency_ms=usage.latency_ms,
        )
        .on_conflict_do_nothing(index_elements=["action_id"])
        .returning(GatewayCall.id)
    )
    inserted_id = (await session.execute(statement)).scalar_one_or_none()
    if inserted_id is not None:
        # Only a newly inserted row is billed, so a late duplicate result must not double-count.
        GATEWAY_CALLS.labels(
            usage.provider, usage.model or "unknown", str(usage.cached).lower()
        ).inc()
        GATEWAY_TOKENS.labels(usage.provider, "input").inc(usage.input_tokens or 0)
        GATEWAY_TOKENS.labels(usage.provider, "output").inc(usage.output_tokens or 0)
        if usage.cost_micros:
            GATEWAY_COST.labels(usage.provider).inc(usage.cost_micros)
    return inserted_id is not None


async def summarize_usage(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    since: datetime | None = None,
    until: datetime | None = None,
) -> UsageTotals:
    """Aggregate one tenant's usage. ``cost_micros`` sums priced calls only."""
    statement = select(
        func.count().label("calls"),
        func.count().filter(GatewayCall.cached.is_(True)).label("cached_calls"),
        func.coalesce(func.sum(GatewayCall.input_tokens), 0).label("input_tokens"),
        func.coalesce(func.sum(GatewayCall.output_tokens), 0).label("output_tokens"),
        func.coalesce(func.sum(GatewayCall.cost_micros), 0).label("cost_micros"),
        func.count()
        .filter(GatewayCall.cost_micros.is_(None))
        .label("unpriced_calls"),
        func.coalesce(func.sum(GatewayCall.saved_cost_micros), 0).label(
            "saved_cost_micros"
        ),
    ).where(GatewayCall.tenant_id == tenant_id)
    if since is not None:
        statement = statement.where(GatewayCall.at >= since)
    if until is not None:
        statement = statement.where(GatewayCall.at < until)

    row = (await session.execute(statement)).one()
    return UsageTotals(
        calls=int(row.calls),
        cached_calls=int(row.cached_calls),
        input_tokens=int(row.input_tokens),
        output_tokens=int(row.output_tokens),
        cost_micros=int(row.cost_micros),
        unpriced_calls=int(row.unpriced_calls),
        saved_cost_micros=int(row.saved_cost_micros),
    )
