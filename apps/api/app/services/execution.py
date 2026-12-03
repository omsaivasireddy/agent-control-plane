"""Action execution: the two transactions that surround a tool call.

The worker first records intent (``approved -> running``) and commits, then calls the handler
with no transaction open, then records the outcome in a new transaction. A crash between the
two leaves the action ``running``, which the next worker treats as unknown rather than replaying
the call (see AGENTS.md).
"""

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.states import ActionState
from app.models.action import Action
from app.services.ledger import transition_action

MAX_ERROR_LENGTH = 2000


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
    action = await transition_action(
        session,
        tenant_id=tenant_id,
        action_id=action_id,
        to_state=target,
        actor=actor,
        note=None if error is None else error[:MAX_ERROR_LENGTH],
    )
    if error is None:
        action.result = result
        action.error = None
    else:
        action.result = None
        action.error = error[:MAX_ERROR_LENGTH]
    await session.flush()
    return action
