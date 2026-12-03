"""The submit use case: ledger insert, then policy, then the first transition.

Kept separate from the ledger so the ledger stays a pure idempotency and state-machine
primitive and policy can evolve without touching it.
"""

import uuid
from collections.abc import Mapping
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.policy import PolicyMode
from app.core.states import ActionState
from app.services.ledger import SubmitResult, submit_action, transition_action
from app.services.policy import evaluate_policy


async def submit_governed_action(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    tool: str,
    args: Mapping[str, Any],
    idempotency_key: str,
    actor: str,
    run_id: uuid.UUID | None = None,
    step_index: int | None = None,
) -> SubmitResult:
    result = await submit_action(
        session,
        tenant_id=tenant_id,
        tool=tool,
        args=args,
        idempotency_key=idempotency_key,
        actor=actor,
        run_id=run_id,
        step_index=step_index,
    )
    if not result.created:
        # The original decision stands; policy is not re-evaluated for a retry.
        return result

    decision = await evaluate_policy(
        session, tenant_id=tenant_id, tool=tool, args=result.action.args
    )
    result.action.policy_mode = decision.mode.value
    result.action.policy_reason = decision.reason

    if decision.mode is PolicyMode.BLOCK:
        await transition_action(
            session,
            tenant_id=tenant_id,
            action_id=result.action.id,
            to_state=ActionState.BLOCKED,
            actor="policy",
            note=decision.reason,
        )
    elif decision.mode is PolicyMode.AUTO_APPROVE:
        await transition_action(
            session,
            tenant_id=tenant_id,
            action_id=result.action.id,
            to_state=ActionState.APPROVED,
            actor="policy",
            note=decision.reason,
        )
    else:
        await session.flush()

    return result
