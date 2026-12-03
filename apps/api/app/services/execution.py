"""Action execution: claiming standalone actions and the two transactions around a handler.

The worker first records intent (``approved -> running``) and commits, then calls the handler
with no transaction open, then records the outcome in a new transaction. A crash between the
two leaves the action ``running``; reconciliation moves it to ``unknown`` rather than replaying
it (see AGENTS.md and ADR 0006).

Run-step actions are claimed through their run's lease; only actions with ``run_id IS NULL``
are claimed here, so the two execution paths cannot pick up the same row.
"""

import uuid
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.states import ActionState
from app.models.action import Action
from app.services.budgets import BudgetExceeded, reserve_budget_action
from app.services.leases import lease_deadline
from app.services.ledger import InvalidTransition, transition_action

MAX_ERROR_LENGTH = 2000
MAX_WORKER_ID_LENGTH = 100


async def begin_action_execution(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    action_id: uuid.UUID,
    actor: str,
) -> Action:
    """Persist the intent to execute. Fails unless the action is approved."""
    return await transition_action(
        session,
        tenant_id=tenant_id,
        action_id=action_id,
        to_state=ActionState.RUNNING,
        actor=actor,
        note="worker started the handler",
    )


async def claim_next_action(
    session: AsyncSession,
    *,
    worker_id: str,
    lease_seconds: int,
) -> Action | None:
    """Claim one approved standalone action. Cross-tenant, worker-only (ADR 0006).

    The tenant budget is reserved under the row lock before the action is moved to ``running``.
    An action whose budget is exhausted is moved to ``blocked`` instead of started, and the
    loop continues to the next candidate so one exhausted tenant cannot stall the queue.
    """
    worker = worker_id[:MAX_WORKER_ID_LENGTH]
    actor = f"worker:{worker}"[:MAX_WORKER_ID_LENGTH]
    while True:
        action = (
            await session.execute(
                select(Action)
                .where(
                    Action.run_id.is_(None),
                    Action.state == ActionState.APPROVED.value,
                    or_(
                        Action.lease_expires_at.is_(None),
                        Action.lease_expires_at < func.now(),
                    ),
                )
                .order_by(Action.created_at, Action.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
        ).scalar_one_or_none()
        if action is None:
            return None

        try:
            await reserve_budget_action(session, tenant_id=action.tenant_id, run_id=None)
        except BudgetExceeded as exc:
            await transition_action(
                session,
                tenant_id=action.tenant_id,
                action_id=action.id,
                to_state=ActionState.BLOCKED,
                actor=actor,
                note=str(exc),
            )
            await session.flush()
            continue

        action.locked_by = worker
        action.lease_expires_at = lease_deadline(lease_seconds)
        await begin_action_execution(
            session,
            tenant_id=action.tenant_id,
            action_id=action.id,
            actor=actor,
        )
        await session.flush()
        return action


async def renew_action_lease(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    action_id: uuid.UUID,
    worker_id: str,
    lease_seconds: int,
) -> Action | None:
    """Extend the lease if this worker still owns a running action."""
    action = (
        await session.execute(
            select(Action)
            .where(
                Action.id == action_id,
                Action.tenant_id == tenant_id,
                Action.locked_by == worker_id[:MAX_WORKER_ID_LENGTH],
                Action.state == ActionState.RUNNING.value,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if action is None:
        return None
    action.lease_expires_at = lease_deadline(lease_seconds)
    await session.flush()
    return action


async def reconcile_stale_actions(
    session: AsyncSession,
    *,
    worker_id: str,
    limit: int = 10,
) -> int:
    """Move standalone actions whose lease expired to ``unknown``.

    Cross-tenant, worker-only (ADR 0006). The handler may already have had its side effect, so
    these rows are never re-executed.
    """
    actions = (
        await session.execute(
            select(Action)
            .where(
                Action.run_id.is_(None),
                Action.state == ActionState.RUNNING.value,
                Action.lease_expires_at.is_not(None),
                Action.lease_expires_at < func.now(),
            )
            .order_by(Action.lease_expires_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
    ).scalars().all()

    actor = f"worker:{worker_id}"[:MAX_WORKER_ID_LENGTH]
    for action in actions:
        updated = await transition_action(
            session,
            tenant_id=action.tenant_id,
            action_id=action.id,
            to_state=ActionState.UNKNOWN,
            actor=actor,
            note="worker lease expired while the action was executing",
        )
        updated.locked_by = None
        updated.lease_expires_at = None
    await session.flush()
    return len(actions)


async def finish_action_execution(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    action_id: uuid.UUID,
    result: dict[str, Any] | None,
    error: str | None,
    actor: str,
) -> Action:
    """Record the outcome. A ``None`` error means success."""
    target = ActionState.FAILED if error is not None else ActionState.SUCCEEDED
    try:
        action = await transition_action(
            session,
            tenant_id=tenant_id,
            action_id=action_id,
            to_state=target,
            actor=actor,
            note=None if error is None else error[:MAX_ERROR_LENGTH],
        )
    except InvalidTransition:
        # A late duplicate result may arrive after the action already reached the same
        # terminal state. That is success, not an error, and must not append a second event.
        existing = await session.get(Action, action_id)
        if existing is not None and existing.state == target.value:
            return existing
        raise
    if error is None:
        action.result = result
        action.error = None
    else:
        action.result = None
        action.error = error[:MAX_ERROR_LENGTH]
    action.locked_by = None
    action.lease_expires_at = None
    await session.flush()
    return action
