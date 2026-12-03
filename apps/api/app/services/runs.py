"""Runs: creation, state transitions, worker leases and checkpoints.

Every function takes an ``AsyncSession`` and never commits; the router or worker owns the
transaction. Run transitions are validated here, audited in ``run_events`` and locked with
``SELECT ... FOR UPDATE`` exactly like action transitions.

``claim_next_run`` is the single cross-tenant query in the system (ADR 0005). It is called
only by the worker, and every query after the claim is scoped by the run's ``tenant_id``.
"""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.digest import digest_args
from app.core.metrics import RUN_TRANSITIONS
from app.core.run_states import ALLOWED_RUN_TRANSITIONS, RunState
from app.core.states import ActionState
from app.models.action import Action
from app.models.run import Run
from app.models.run_event import RunEvent
from app.services.budgets import create_run_budget
from app.services.leases import lease_deadline
from app.services.ledger import (
    MAX_IDEMPOTENCY_KEY_LENGTH,
    MAX_TOOL_NAME_LENGTH,
    transition_action,
)

MAX_STEPS_PER_RUN = 50


class RunError(Exception):
    """Base class for run failures that map to client errors."""


class RunNotFound(RunError):
    """No run with this id exists for the given tenant."""


class RunIdempotencyConflict(RunError):
    """The key is already used by a run with a different plan."""


class InvalidRunTransition(RunError):
    """The requested run state change is not allowed."""


@dataclass(frozen=True, slots=True)
class CreateRunResult:
    run: Run
    created: bool


def _plan_idempotency_key(key: str) -> None:
    if not key or len(key) > MAX_IDEMPOTENCY_KEY_LENGTH:
        raise ValueError(
            f"idempotency_key must be 1..{MAX_IDEMPOTENCY_KEY_LENGTH} characters"
        )


def build_plan(steps: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Validate and freeze the step list. The worker only ever reads this copy."""
    if not steps:
        raise ValueError("a run needs at least one step")
    if len(steps) > MAX_STEPS_PER_RUN:
        raise ValueError(f"a run can have at most {MAX_STEPS_PER_RUN} steps")

    plan: list[dict[str, Any]] = []
    for index, step in enumerate(steps):
        tool = step.get("tool")
        args = step.get("args", {})
        if not isinstance(tool, str) or not tool or len(tool) > MAX_TOOL_NAME_LENGTH:
            raise ValueError(f"step {index}: tool must be 1..{MAX_TOOL_NAME_LENGTH} characters")
        if not isinstance(args, Mapping):
            raise TypeError(f"step {index}: args must be an object")
        plan.append({"tool": tool, "args": dict(args)})
    return plan


def _plan_document(
    plan: Sequence[Mapping[str, Any]],
    limit_micros: int | None,
    limit_actions: int | None,
    source_run_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """The identity of a run for idempotency: the steps plus any attached budget or lineage.

    The budget is included only when one is set, so runs without a budget keep the digest they
    had before budgets existed and their replays stay idempotent. The source run is included
    only for replays, so replaying the same plan from two different runs is two units of work.
    """
    document: dict[str, Any] = {"steps": list(plan)}
    if limit_micros is not None or limit_actions is not None:
        document["budget"] = {
            "limit_micros": limit_micros,
            "limit_actions": limit_actions,
        }
    if source_run_id is not None:
        document["replay_of"] = str(source_run_id)
    return document


async def create_run(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    steps: Sequence[Mapping[str, Any]],
    idempotency_key: str,
    actor: str,
    limit_micros: int | None = None,
    limit_actions: int | None = None,
    source_run_id: uuid.UUID | None = None,
    replay_overrides: dict[str, Any] | None = None,
) -> CreateRunResult:
    """Insert a run once per (tenant, idempotency key), like the action ledger.

    A reused key with a different plan is a conflict: the caller asked for a run that was
    never accepted, and quietly returning the old plan would hide that. An optional run budget
    and a replay's source run are part of the plan's identity, so reusing a key with a
    different budget or a different source is a conflict too.
    """
    _plan_idempotency_key(idempotency_key)
    plan = build_plan(steps)
    digest = digest_args(
        _plan_document(plan, limit_micros, limit_actions, source_run_id)
    )

    statement = (
        pg_insert(Run)
        .values(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            status=RunState.PENDING.value,
            idempotency_key=idempotency_key,
            plan_json=plan,
            plan_digest=digest,
            source_run_id=source_run_id,
            replay_overrides=replay_overrides,
            total_steps=len(plan),
            next_step=0,
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "idempotency_key"])
        .returning(Run.id)
    )
    inserted_id = (await session.execute(statement)).scalar_one_or_none()

    if inserted_id is not None:
        _append_event(
            session,
            run_id=inserted_id,
            from_state=None,
            to_state=RunState.PENDING,
            actor=actor,
        )
        await session.flush()
        run = await session.get(Run, inserted_id)
        if run is None:  # pragma: no cover - row inserted in this transaction
            raise RunError("inserted run disappeared before it could be read")
        await create_run_budget(
            session,
            tenant_id=tenant_id,
            run_id=inserted_id,
            limit_micros=limit_micros,
            limit_actions=limit_actions,
        )
        return CreateRunResult(run=run, created=True)

    existing = (
        await session.execute(
            select(Run).where(
                Run.tenant_id == tenant_id,
                Run.idempotency_key == idempotency_key,
            )
        )
    ).scalar_one_or_none()
    if existing is None:  # pragma: no cover - conflicting row was rolled back
        raise RunError("idempotency key conflict without a visible row; retry the create")
    if existing.plan_digest != digest:
        raise RunIdempotencyConflict(
            "idempotency key was already used for a different plan"
        )
    return CreateRunResult(run=existing, created=False)


async def load_run(
    session: AsyncSession, *, tenant_id: uuid.UUID, run_id: uuid.UUID
) -> Run:
    run = (
        await session.execute(
            select(Run).where(Run.id == run_id, Run.tenant_id == tenant_id)
        )
    ).scalar_one_or_none()
    if run is None:
        raise RunNotFound(f"run {run_id} not found for this tenant")
    return run


async def transition_run(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    run_id: uuid.UUID,
    to_state: RunState | str,
    actor: str,
    note: str | None = None,
) -> Run:
    run = (
        await session.execute(
            select(Run)
            .where(Run.id == run_id, Run.tenant_id == tenant_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if run is None:
        raise RunNotFound(f"run {run_id} not found for this tenant")
    await _transition_locked(session, run=run, to_state=to_state, actor=actor, note=note)
    return run


async def claim_next_run(
    session: AsyncSession,
    *,
    worker_id: str,
    lease_seconds: int,
) -> Run | None:
    """Claim one due run. The only cross-tenant query (ADR 0005).

    ``SKIP LOCKED`` lets several workers poll the same table without blocking each other:
    each gets a different row, or none. A run is due when it is pending, or running with an
    expired lease, which is how a crashed worker's work is picked up.
    """
    run = (
        await session.execute(
            select(Run)
            .where(
                Run.status.in_((RunState.PENDING.value, RunState.RUNNING.value)),
                or_(
                    Run.lease_expires_at.is_(None),
                    Run.lease_expires_at < func.now(),
                ),
            )
            .order_by(Run.created_at, Run.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
    ).scalar_one_or_none()
    if run is None:
        return None

    if run.status == RunState.PENDING.value:
        await _transition_locked(
            session,
            run=run,
            to_state=RunState.RUNNING,
            actor=f"worker:{worker_id}",
            note="claimed",
        )
    run.locked_by = worker_id[:100]
    run.lease_expires_at = lease_deadline(lease_seconds)
    run.attempts += 1
    await session.flush()
    return run


async def renew_run_lease(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    run_id: uuid.UUID,
    worker_id: str,
    lease_seconds: int,
) -> Run | None:
    """Extend the lease if this worker still owns the run; otherwise return ``None``.

    Ownership is re-checked under a row lock before every step and before recording an
    outcome, so a worker whose lease expired cannot advance someone else's checkpoint.
    """
    run = (
        await session.execute(
            select(Run)
            .where(
                Run.id == run_id,
                Run.tenant_id == tenant_id,
                Run.locked_by == worker_id[:100],
                Run.status == RunState.RUNNING.value,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if run is None:
        return None
    run.lease_expires_at = lease_deadline(lease_seconds)
    await session.flush()
    return run


async def finish_run(
    session: AsyncSession,
    *,
    run: Run,
    to_state: RunState,
    actor: str,
    note: str | None = None,
    error: str | None = None,
) -> Run:
    """Move a run to a terminal or waiting state and release the lease."""
    await _transition_locked(
        session, run=run, to_state=to_state, actor=actor, note=note
    )
    if error is not None:
        run.error = error[:2000]
    _release_lease(run)
    await session.flush()
    return run


async def release_waiting_run(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    run_id: uuid.UUID,
    approved: bool,
    actor: str,
    note: str | None = None,
) -> Run | None:
    """Wake a run that was waiting on this action, or fail it on rejection.

    Called inside the approver's transaction. On approval the run becomes claimable again
    immediately, because its lease is cleared.
    """
    run = (
        await session.execute(
            select(Run)
            .where(Run.id == run_id, Run.tenant_id == tenant_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if run is None or run.status != RunState.WAITING_APPROVAL.value:
        return None

    if approved:
        await _transition_locked(
            session,
            run=run,
            to_state=RunState.RUNNING,
            actor=actor,
            note=note or "step approved",
        )
    else:
        await _transition_locked(
            session,
            run=run,
            to_state=RunState.FAILED,
            actor=actor,
            note=note or "step rejected",
        )
        run.error = "a step was rejected by an approver"
    _release_lease(run)
    await session.flush()
    return run


async def cancel_run(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    run_id: uuid.UUID,
    actor: str,
) -> Run:
    run = (
        await session.execute(
            select(Run)
            .where(Run.id == run_id, Run.tenant_id == tenant_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if run is None:
        raise RunNotFound(f"run {run_id} not found for this tenant")
    if run.status not in (RunState.PENDING.value, RunState.WAITING_APPROVAL.value):
        raise InvalidRunTransition(f"cannot cancel a run in state {run.status!r}")
    if run.status == RunState.WAITING_APPROVAL.value:
        # Do not leave a pending action in the approval queue for a run nobody will continue.
        action = (
            await session.execute(
                select(Action)
                .where(
                    Action.run_id == run.id,
                    Action.step_index == run.next_step,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if action is not None and action.state == ActionState.PENDING.value:
            await transition_action(
                session,
                tenant_id=tenant_id,
                action_id=action.id,
                to_state=ActionState.REJECTED,
                actor=actor,
                note="run canceled",
            )
    await _transition_locked(
        session,
        run=run,
        to_state=RunState.CANCELED,
        actor=actor,
        note="canceled by request",
    )
    _release_lease(run)
    await session.flush()
    return run


def release_lease(run: Run) -> None:
    _release_lease(run)


def _release_lease(run: Run) -> None:
    run.locked_by = None
    run.lease_expires_at = None


async def _transition_locked(
    session: AsyncSession,
    *,
    run: Run,
    to_state: RunState | str,
    actor: str,
    note: str | None,
) -> None:
    try:
        current = RunState(run.status)
        target = RunState(to_state)
    except ValueError as exc:
        raise InvalidRunTransition(f"unknown run state in transition: {exc}") from exc

    if target not in ALLOWED_RUN_TRANSITIONS[current]:
        raise InvalidRunTransition(f"{current.value} -> {target.value} is not allowed")

    run.status = target.value
    _append_event(
        session,
        run_id=run.id,
        from_state=current,
        to_state=target,
        actor=actor,
        note=note,
    )
    await session.flush()
    RUN_TRANSITIONS.labels(target.value).inc()


def _append_event(
    session: AsyncSession,
    *,
    run_id: uuid.UUID,
    from_state: RunState | None,
    to_state: RunState,
    actor: str,
    note: str | None = None,
) -> None:
    session.add(
        RunEvent(
            run_id=run_id,
            from_state=from_state.value if from_state is not None else None,
            to_state=to_state.value,
            actor=actor,
            note=note,
        )
    )
