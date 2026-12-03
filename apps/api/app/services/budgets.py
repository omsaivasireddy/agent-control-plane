"""Budgets: tenant and run limits enforced with row-locked counters.

A budget is a hard gate before execution, not a post-hoc report. The worker reserves one action
and checks the cost already committed, then records actual cost in the same transaction as the
action outcome. Cost can overshoot by the one call that was already in flight; the next action
is blocked. See ADR 0008.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.metrics import BUDGET_BLOCKED
from app.models.budget import Budget

SCOPE_TENANT = "tenant"
SCOPE_RUN = "run"


class BudgetExceeded(Exception):
    """The tenant or run budget is exhausted, so the action must not start."""

    def __init__(
        self,
        scope: str,
        *,
        limit_micros: int | None = None,
        spent_micros: int = 0,
        limit_actions: int | None = None,
        spent_actions: int = 0,
    ) -> None:
        self.scope = scope
        self.limit_micros = limit_micros
        self.spent_micros = spent_micros
        self.limit_actions = limit_actions
        self.spent_actions = spent_actions
        if limit_actions is not None and spent_actions >= limit_actions:
            reason = f"{scope} action budget exhausted ({spent_actions}/{limit_actions})"
        else:
            reason = f"{scope} cost budget exhausted ({spent_micros}/{limit_micros} micro-USD)"
        super().__init__(reason)


@dataclass(frozen=True, slots=True)
class BudgetView:
    scope: str
    limit_micros: int | None
    limit_actions: int | None
    spent_micros: int
    spent_actions: int

    @property
    def remaining_micros(self) -> int | None:
        if self.limit_micros is None:
            return None
        return max(self.limit_micros - self.spent_micros, 0)

    @property
    def remaining_actions(self) -> int | None:
        if self.limit_actions is None:
            return None
        return max(self.limit_actions - self.spent_actions, 0)


def _validate_limits(limit_micros: int | None, limit_actions: int | None) -> None:
    if limit_micros is not None and limit_micros < 0:
        raise ValueError("limit_micros cannot be negative")
    if limit_actions is not None and limit_actions < 0:
        raise ValueError("limit_actions cannot be negative")


def _raise_if_exceeded(budget: Budget | None, scope: str) -> None:
    if budget is None:
        return
    if budget.limit_actions is not None and budget.spent_actions >= budget.limit_actions:
        BUDGET_BLOCKED.labels(scope).inc()
        raise BudgetExceeded(
            scope,
            limit_actions=budget.limit_actions,
            spent_actions=budget.spent_actions,
            limit_micros=budget.limit_micros,
            spent_micros=budget.spent_micros,
        )
    if budget.limit_micros is not None and budget.spent_micros >= budget.limit_micros:
        BUDGET_BLOCKED.labels(scope).inc()
        raise BudgetExceeded(
            scope,
            limit_micros=budget.limit_micros,
            spent_micros=budget.spent_micros,
            limit_actions=budget.limit_actions,
            spent_actions=budget.spent_actions,
        )


def view_of(budget: Budget | None, *, scope: str) -> BudgetView:
    if budget is None:
        return BudgetView(
            scope=scope,
            limit_micros=None,
            limit_actions=None,
            spent_micros=0,
            spent_actions=0,
        )
    return BudgetView(
        scope=budget.scope,
        limit_micros=budget.limit_micros,
        limit_actions=budget.limit_actions,
        spent_micros=budget.spent_micros,
        spent_actions=budget.spent_actions,
    )


async def ensure_tenant_budget(
    session: AsyncSession, *, tenant_id: uuid.UUID
) -> None:
    """Create the unlimited tenant budget row if it does not exist yet."""
    statement = (
        pg_insert(Budget)
        .values(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            scope=SCOPE_TENANT,
            run_id=None,
            limit_micros=None,
            limit_actions=None,
            spent_micros=0,
            spent_actions=0,
        )
        .on_conflict_do_nothing(
            index_elements=["tenant_id"],
            index_where=text("scope = 'tenant'"),
        )
    )
    await session.execute(statement)


async def get_tenant_budget(
    session: AsyncSession, *, tenant_id: uuid.UUID
) -> Budget | None:
    return (
        await session.execute(
            select(Budget).where(
                Budget.tenant_id == tenant_id, Budget.scope == SCOPE_TENANT
            )
        )
    ).scalar_one_or_none()


async def set_tenant_budget(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    limit_micros: int | None,
    limit_actions: int | None,
) -> Budget:
    _validate_limits(limit_micros, limit_actions)
    statement = (
        pg_insert(Budget)
        .values(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            scope=SCOPE_TENANT,
            run_id=None,
            limit_micros=limit_micros,
            limit_actions=limit_actions,
            spent_micros=0,
            spent_actions=0,
        )
        .on_conflict_do_update(
            index_elements=["tenant_id"],
            index_where=text("scope = 'tenant'"),
            set_={
                "limit_micros": limit_micros,
                "limit_actions": limit_actions,
                "updated_at": func.now(),
            },
        )
    )
    await session.execute(statement)
    budget = await get_tenant_budget(session, tenant_id=tenant_id)
    if budget is None:  # pragma: no cover - the upsert above always creates the row
        raise RuntimeError("tenant budget row disappeared after upsert")
    return budget


async def get_run_budget(
    session: AsyncSession, *, tenant_id: uuid.UUID, run_id: uuid.UUID
) -> Budget | None:
    return (
        await session.execute(
            select(Budget).where(
                Budget.tenant_id == tenant_id,
                Budget.run_id == run_id,
                Budget.scope == SCOPE_RUN,
            )
        )
    ).scalar_one_or_none()


async def create_run_budget(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    run_id: uuid.UUID,
    limit_micros: int | None,
    limit_actions: int | None,
) -> Budget | None:
    """Attach a budget to a run. Both limits unset means no run budget row."""
    if limit_micros is None and limit_actions is None:
        return None
    _validate_limits(limit_micros, limit_actions)
    statement = (
        pg_insert(Budget)
        .values(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            scope=SCOPE_RUN,
            run_id=run_id,
            limit_micros=limit_micros,
            limit_actions=limit_actions,
            spent_micros=0,
            spent_actions=0,
        )
        .on_conflict_do_nothing(
            index_elements=["run_id"],
            index_where=text("scope = 'run'"),
        )
    )
    await session.execute(statement)
    return await get_run_budget(session, tenant_id=tenant_id, run_id=run_id)


async def reserve_budget_action(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    run_id: uuid.UUID | None = None,
) -> None:
    """Lock the budget rows, check both limits and reserve one action.

    The increment and the action's ``approved -> running`` transition share a transaction, so a
    crash before the handler cannot consume budget and a budget rejection cannot start a call.
    """
    await ensure_tenant_budget(session, tenant_id=tenant_id)
    tenant_budget = (
        await session.execute(
            select(Budget)
            .where(
                Budget.tenant_id == tenant_id, Budget.scope == SCOPE_TENANT
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if tenant_budget is None:  # pragma: no cover - ensure_tenant_budget just created it
        raise RuntimeError("tenant budget row missing after ensure")

    run_budget = None
    if run_id is not None:
        run_budget = (
            await session.execute(
                select(Budget)
                .where(
                    Budget.tenant_id == tenant_id,
                    Budget.run_id == run_id,
                    Budget.scope == SCOPE_RUN,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()

    # Always lock tenant then run, in that order, so two workers cannot deadlock.
    _raise_if_exceeded(tenant_budget, SCOPE_TENANT)
    _raise_if_exceeded(run_budget, SCOPE_RUN)

    tenant_budget.spent_actions += 1
    if run_budget is not None:
        run_budget.spent_actions += 1
    await session.flush()


async def record_budget_cost(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    run_id: uuid.UUID | None,
    cost_micros: int | None,
) -> None:
    """Add actual cost to the tenant and run counters, in the outcome transaction.

    Call this only when the matching ``gateway_calls`` row was newly inserted. That unique row
    is what makes a late duplicate result unable to bill the budget twice.
    """
    if not cost_micros or cost_micros <= 0:
        return

    tenant_statement = (
        pg_insert(Budget)
        .values(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            scope=SCOPE_TENANT,
            run_id=None,
            limit_micros=None,
            limit_actions=None,
            spent_micros=cost_micros,
            spent_actions=0,
        )
        .on_conflict_do_update(
            index_elements=["tenant_id"],
            index_where=text("scope = 'tenant'"),
            set_={
                "spent_micros": Budget.spent_micros + cost_micros,
                "updated_at": func.now(),
            },
        )
    )
    await session.execute(tenant_statement)

    if run_id is not None:
        await session.execute(
            update(Budget)
            .where(
                Budget.tenant_id == tenant_id,
                Budget.run_id == run_id,
                Budget.scope == SCOPE_RUN,
            )
            .values(
                spent_micros=Budget.spent_micros + cost_micros,
                updated_at=func.now(),
            )
        )
    await session.flush()
