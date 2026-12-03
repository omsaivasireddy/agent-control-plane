"""The action ledger: idempotent submission, the state machine and the audit trail.

Transaction ownership: ledger functions never commit. The caller (router, worker or test)
owns the unit of work and commits once, so several ledger calls can compose atomically.
"""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.digest import digest_args
from app.core.metrics import ACTION_TRANSITIONS, ACTIONS_SUBMITTED
from app.core.states import ALLOWED_TRANSITIONS, ActionState
from app.models.action import Action
from app.models.action_event import ActionEvent

MAX_IDEMPOTENCY_KEY_LENGTH = 200
MAX_TOOL_NAME_LENGTH = 200


class LedgerError(Exception):
    """Base class for ledger failures that map to client errors."""


class IdempotencyConflict(LedgerError):
    """The key is already used for a different tool or argument payload."""


class ActionNotFound(LedgerError):
    """No action with this id exists for the given tenant."""


class InvalidTransition(LedgerError):
    """The requested state change is not allowed by the state machine."""


@dataclass(frozen=True, slots=True)
class SubmitResult:
    action: Action
    created: bool


def _validate_submit(tool: str, idempotency_key: str) -> None:
    if not tool or len(tool) > MAX_TOOL_NAME_LENGTH:
        raise ValueError(f"tool must be 1..{MAX_TOOL_NAME_LENGTH} characters")
    if not idempotency_key or len(idempotency_key) > MAX_IDEMPOTENCY_KEY_LENGTH:
        raise ValueError(
            f"idempotency_key must be 1..{MAX_IDEMPOTENCY_KEY_LENGTH} characters"
        )


async def submit_action(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    tool: str,
    args: Mapping[str, Any],
    idempotency_key: str,
    actor: str = "agent",
    run_id: uuid.UUID | None = None,
    step_index: int | None = None,
) -> SubmitResult:
    """Insert an action exactly once per (tenant, idempotency key).

    The insert is the arbitration point: ``ON CONFLICT DO NOTHING`` means concurrent
    duplicates block on the unique index and the loser reads the winner's row instead of
    executing again. A reused key with a different tool or payload is an error, not a
    silent replay, because the caller asked for something that was never approved.
    """
    _validate_submit(tool, idempotency_key)
    payload = dict(args)
    digest = digest_args(payload)

    statement = (
        pg_insert(Action)
        .values(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            run_id=run_id,
            step_index=step_index,
            tool=tool,
            args=payload,
            args_digest=digest,
            idempotency_key=idempotency_key,
            state=ActionState.PENDING.value,
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "idempotency_key"])
        .returning(Action.id)
    )
    inserted_id = (await session.execute(statement)).scalar_one_or_none()

    if inserted_id is not None:
        _append_event(
            session,
            action_id=inserted_id,
            from_state=None,
            to_state=ActionState.PENDING,
            actor=actor,
        )
        await session.flush()
        action = await session.get(Action, inserted_id)
        if action is None:  # pragma: no cover - the row was inserted in this transaction
            raise LedgerError("inserted action disappeared before it could be read")
        ACTIONS_SUBMITTED.labels("created").inc()
        return SubmitResult(action=action, created=True)

    existing = (
        await session.execute(
            select(Action).where(
                Action.tenant_id == tenant_id,
                Action.idempotency_key == idempotency_key,
            )
        )
    ).scalar_one_or_none()
    if existing is None:  # pragma: no cover - conflicting row was rolled back
        raise LedgerError("idempotency key conflict without a visible row; retry the submit")
    if existing.tool != tool or existing.args_digest != digest:
        ACTIONS_SUBMITTED.labels("conflict").inc()
        raise IdempotencyConflict(
            "idempotency key was already used with a different tool or arguments"
        )
    ACTIONS_SUBMITTED.labels("duplicate").inc()
    return SubmitResult(action=existing, created=False)


async def transition_action(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    action_id: uuid.UUID,
    to_state: ActionState | str,
    actor: str,
    note: str | None = None,
) -> Action:
    """Move one action to a new state and append the audit row in the same transaction.

    The row is locked with ``SELECT ... FOR UPDATE`` so concurrent transitions serialise:
    the second caller observes the new state and fails the state-machine check instead of
    overwriting it.
    """
    action = (
        await session.execute(
            select(Action)
            .where(Action.id == action_id, Action.tenant_id == tenant_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if action is None:
        raise ActionNotFound(f"action {action_id} not found for this tenant")

    try:
        current = ActionState(action.state)
        target = ActionState(to_state)
    except ValueError as exc:
        raise InvalidTransition(f"unknown state in transition: {exc}") from exc

    if target not in ALLOWED_TRANSITIONS[current]:
        raise InvalidTransition(f"{current.value} -> {target.value} is not allowed")

    action.state = target.value
    _append_event(
        session,
        action_id=action.id,
        from_state=current,
        to_state=target,
        actor=actor,
        note=note,
    )
    await session.flush()
    ACTION_TRANSITIONS.labels(target.value).inc()
    return action


def _append_event(
    session: AsyncSession,
    *,
    action_id: uuid.UUID,
    from_state: ActionState | None,
    to_state: ActionState,
    actor: str,
    note: str | None = None,
) -> None:
    session.add(
        ActionEvent(
            action_id=action_id,
            from_state=from_state.value if from_state is not None else None,
            to_state=to_state.value,
            actor=actor,
            note=note,
        )
    )
