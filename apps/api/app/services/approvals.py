"""Human decisions on pending actions, bound to the exact arguments that were reviewed."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.states import ActionState
from app.models.action import Action
from app.models.approval import Approval
from app.services.ledger import ActionNotFound, transition_action
from app.services.runs import release_waiting_run


class ApprovalDigestMismatch(Exception):
    """The approver decided on a different payload than the one stored."""


async def decide_action(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    action_id: uuid.UUID,
    decision: ActionState | str,
    args_digest: str,
    decided_by: str,
    note: str | None = None,
) -> Action:
    """Approve or reject one pending action, recording the decision immutably.

    The digest check is what makes approval meaningful: if the agent re-submits with changed
    arguments, the old approval cannot be replayed against the new payload.
    """
    try:
        target = ActionState(decision)
    except ValueError as exc:
        raise ValueError("decision must be 'approved' or 'rejected'") from exc
    if target not in (ActionState.APPROVED, ActionState.REJECTED):
        raise ValueError("decision must be 'approved' or 'rejected'")

    action = (
        await session.execute(
            select(Action)
            .where(Action.id == action_id, Action.tenant_id == tenant_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if action is None:
        raise ActionNotFound(f"action {action_id} not found for this tenant")
    if action.args_digest != args_digest:
        raise ApprovalDigestMismatch(
            "args_digest does not match the stored action; re-read the action and decide again"
        )

    action = await transition_action(
        session,
        tenant_id=tenant_id,
        action_id=action_id,
        to_state=target,
        actor=decided_by,
        note=note,
    )
    session.add(
        Approval(
            tenant_id=tenant_id,
            action_id=action_id,
            args_digest=args_digest,
            decided_by=decided_by,
            decision=target.value,
            note=note,
        )
    )
    if action.run_id is not None:
        await release_waiting_run(
            session,
            tenant_id=tenant_id,
            run_id=action.run_id,
            approved=target is ActionState.APPROVED,
            actor=decided_by,
            note=note,
        )
    await session.flush()
    return action
