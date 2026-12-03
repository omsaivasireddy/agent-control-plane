"""Durable run worker.

The loop is deliberately small: claim one run, then advance it until it finishes, waits for an
approval, or loses its lease. Each step is a normal governed action, so policy, approvals and
the audit trail apply unchanged.

Crash safety rests on three rules:
- the run is owned by a lease, never by an in-memory flag;
- a step's action is created with a deterministic idempotency key, so re-submitting after a
  crash returns the existing action instead of creating a second one;
- the run checkpoint advances in the same transaction that records the step's outcome.

A handler call never happens inside a transaction. Intent is committed first, the handler runs,
then the outcome is recorded in a new transaction. An action left ``running`` is reported as
``unknown``, never re-executed.
"""

import argparse
import asyncio
import logging
import os
import signal
import socket
import uuid

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.core.db import SessionLocal, engine
from app.core.metrics import serve_metrics
from app.core.run_states import RunState
from app.core.states import ActionState
from app.core.tooling import ToolContext
from app.core.tracing import init_tracing, shutdown_tracing
from app.gateway.runtime import close_gateway
from app.services.budgets import (
    BudgetExceeded,
    record_budget_cost,
    reserve_budget_action,
)
from app.services.execution import (
    begin_action_execution,
    claim_next_action,
    finish_action_execution,
    reconcile_stale_actions,
    renew_action_lease,
)
from app.services.ledger import ActionNotFound, InvalidTransition, transition_action
from app.services.runs import (
    claim_next_run,
    finish_run,
    renew_run_lease,
)
from app.services.submission import submit_governed_action
from app.services.usage import record_gateway_usage
from app.workers.tools import invoke_tool

logger = logging.getLogger("acp.worker")

SessionFactory = async_sessionmaker[AsyncSession]

SUCCEEDED = RunState.SUCCEEDED.value
WAITING_APPROVAL = RunState.WAITING_APPROVAL.value
FAILED = RunState.FAILED.value
BLOCKED = RunState.BLOCKED.value
UNKNOWN = RunState.UNKNOWN.value
LOST = "lost"


def step_key(run_id: uuid.UUID, index: int) -> str:
    """Deterministic per-step key: the idempotency constraint is the replay guard."""
    return f"run:{run_id}:{index}"


def resolve_worker_id() -> str:
    if settings.worker_id:
        return settings.worker_id
    return f"{socket.gethostname()}:{os.getpid()}"


async def run_once(
    session_factory: SessionFactory,
    *,
    worker_id: str | None = None,
) -> bool:
    """Claim and process at most one run. Returns ``False`` when nothing was due."""
    worker = (worker_id or resolve_worker_id())[:100]
    async with session_factory() as session:
        run = await claim_next_run(
            session,
            worker_id=worker,
            lease_seconds=settings.worker_lease_seconds,
        )
        await session.commit()
        if run is None:
            return False
        run_id, tenant_id = run.id, run.tenant_id

    await advance_run(
        session_factory, run_id=run_id, tenant_id=tenant_id, worker_id=worker
    )
    return True


async def advance_run(
    session_factory: SessionFactory,
    *,
    run_id: uuid.UUID,
    tenant_id: uuid.UUID,
    worker_id: str,
) -> str:
    """Advance one run until it stops making progress. Safe to call twice."""
    actor = f"worker:{worker_id}"[:100]

    while True:
        async with session_factory() as session:
            run = await renew_run_lease(
                session,
                tenant_id=tenant_id,
                run_id=run_id,
                worker_id=worker_id,
                lease_seconds=settings.worker_lease_seconds,
            )
            if run is None:
                return LOST

            plan = list(run.plan_json)
            index = run.next_step
            if index >= run.total_steps:
                await finish_run(
                    session,
                    run=run,
                    to_state=RunState.SUCCEEDED,
                    actor=actor,
                    note="all steps succeeded",
                )
                await session.commit()
                return SUCCEEDED

            step = plan[index]
            result = await submit_governed_action(
                session,
                tenant_id=tenant_id,
                tool=step["tool"],
                args=step["args"],
                idempotency_key=step_key(run_id, index),
                actor=actor,
                run_id=run_id,
                step_index=index,
            )
            action = result.action
            state = ActionState(action.state)

            if state is ActionState.PENDING:
                await finish_run(
                    session,
                    run=run,
                    to_state=RunState.WAITING_APPROVAL,
                    actor=actor,
                    note=f"step {index} needs approval",
                )
                await session.commit()
                return WAITING_APPROVAL

            if state is ActionState.BLOCKED:
                await finish_run(
                    session,
                    run=run,
                    to_state=RunState.BLOCKED,
                    actor=actor,
                    note=f"step {index} blocked by policy",
                    error=action.policy_reason or "blocked by policy",
                )
                await session.commit()
                return BLOCKED

            if state is ActionState.REJECTED:
                await finish_run(
                    session,
                    run=run,
                    to_state=RunState.FAILED,
                    actor=actor,
                    note=f"step {index} rejected",
                    error="a step was rejected",
                )
                await session.commit()
                return FAILED

            if state is ActionState.FAILED:
                await finish_run(
                    session,
                    run=run,
                    to_state=RunState.FAILED,
                    actor=actor,
                    note=f"step {index} failed",
                    error=action.error or "step failed",
                )
                await session.commit()
                return FAILED

            if state is ActionState.UNKNOWN:
                await finish_run(
                    session,
                    run=run,
                    to_state=RunState.UNKNOWN,
                    actor=actor,
                    note=f"step {index} has an unknown outcome",
                    error="step outcome is unknown; inspect the action before retrying",
                )
                await session.commit()
                return UNKNOWN

            if state is ActionState.RUNNING:
                # A previous worker committed the intent and then died. The handler may have
                # run, so replaying it would risk a duplicate side effect.
                await transition_action(
                    session,
                    tenant_id=tenant_id,
                    action_id=action.id,
                    to_state=ActionState.UNKNOWN,
                    actor=actor,
                    note="worker lease expired while the step was executing",
                )
                await finish_run(
                    session,
                    run=run,
                    to_state=RunState.UNKNOWN,
                    actor=actor,
                    note=f"step {index} was in flight when a worker died",
                    error="step outcome is unknown; inspect the action before retrying",
                )
                await session.commit()
                return UNKNOWN

            if state is ActionState.SUCCEEDED:
                # Only possible when a previous attempt committed the outcome but not the
                # checkpoint; advancing here keeps the two consistent.
                if run.next_step == index:
                    run.next_step = index + 1
                    run.error = None
                await session.commit()
                continue

            if state is not ActionState.APPROVED:  # pragma: no cover - enum is exhaustive
                raise RuntimeError(f"unexpected action state {state.value!r}")

            action_id = action.id
            tool = action.tool
            args = dict(action.args)
            # Commit the approval (or the replayed action) before the handler runs.
            await session.commit()

        # The handler runs with no transaction and no row lock held.
        try:
            async with session_factory() as session:
                run = await renew_run_lease(
                    session,
                    tenant_id=tenant_id,
                    run_id=run_id,
                    worker_id=worker_id,
                    lease_seconds=settings.worker_lease_seconds,
                )
                if run is None:
                    return LOST
                try:
                    await reserve_budget_action(
                        session, tenant_id=tenant_id, run_id=run_id
                    )
                except BudgetExceeded as exc:
                    # Budgets are a hard gate between approval and execution: the step is
                    # blocked and the run stops, so an exhausted budget never starts a call.
                    await transition_action(
                        session,
                        tenant_id=tenant_id,
                        action_id=action_id,
                        to_state=ActionState.BLOCKED,
                        actor="budget",
                        note=str(exc),
                    )
                    await finish_run(
                        session,
                        run=run,
                        to_state=RunState.BLOCKED,
                        actor=actor,
                        note=f"step {index} blocked by budget",
                        error=str(exc),
                    )
                    await session.commit()
                    return BLOCKED
                await begin_action_execution(
                    session,
                    tenant_id=tenant_id,
                    action_id=action_id,
                    actor=actor,
                )
                await session.commit()
        except (InvalidTransition, ActionNotFound):
            # Another owner changed the action between the submit and the start.
            return LOST

        tool_result = None
        error: str | None = None
        context = ToolContext(
            tenant_id=tenant_id,
            action_id=action_id,
            run_id=run_id,
            actor=actor,
        )
        try:
            tool_result = await invoke_tool(tool, args, context=context)
        except Exception as exc:  # noqa: BLE001 - a handler failure is data, not a crash
            error = f"{type(exc).__name__}: {exc}"[:2000]
            logger.warning("tool %s failed for run %s: %s", tool, run_id, error)

        async with session_factory() as session:
            run = await renew_run_lease(
                session,
                tenant_id=tenant_id,
                run_id=run_id,
                worker_id=worker_id,
                lease_seconds=settings.worker_lease_seconds,
            )
            await finish_action_execution(
                session,
                tenant_id=tenant_id,
                action_id=action_id,
                result=tool_result.payload if tool_result is not None else None,
                error=error,
                actor=actor,
            )
            if tool_result is not None and tool_result.usage is not None:
                billed = await record_gateway_usage(
                    session,
                    tenant_id=tenant_id,
                    action_id=action_id,
                    run_id=run_id,
                    usage=tool_result.usage,
                )
                if billed:
                    # Bill the budget only for a newly inserted usage row, so a late duplicate
                    # result cannot charge the tenant or the run twice.
                    await record_budget_cost(
                        session,
                        tenant_id=tenant_id,
                        run_id=run_id,
                        cost_micros=tool_result.usage.cost_micros,
                    )
            if run is not None and run.next_step == index:
                if error is None:
                    run.next_step = index + 1
                    run.error = None
                else:
                    await finish_run(
                        session,
                        run=run,
                        to_state=RunState.FAILED,
                        actor=actor,
                        note=f"step {index} failed",
                        error=error,
                    )
            await session.commit()

        if error is not None:
            return FAILED


async def execute_action(
    session_factory: SessionFactory,
    *,
    action_id: uuid.UUID,
    tenant_id: uuid.UUID,
    worker_id: str,
) -> str:
    """Execute one claimed standalone action. Safe to call twice."""
    actor = f"worker:{worker_id}"[:100]
    async with session_factory() as session:
        action = await renew_action_lease(
            session,
            tenant_id=tenant_id,
            action_id=action_id,
            worker_id=worker_id,
            lease_seconds=settings.worker_lease_seconds,
        )
        if action is None:
            return LOST
        tool = action.tool
        args = dict(action.args)
        await session.commit()

    context = ToolContext(
        tenant_id=tenant_id,
        action_id=action_id,
        run_id=None,
        actor=actor,
    )
    tool_result = None
    error: str | None = None
    try:
        tool_result = await invoke_tool(tool, args, context=context)
    except Exception as exc:  # noqa: BLE001 - a handler failure is data, not a crash
        error = f"{type(exc).__name__}: {exc}"[:2000]
        logger.warning("tool %s failed for action %s: %s", tool, action_id, error)

    async with session_factory() as session:
        # Best effort: if the lease was lost, the late result can still settle an unknown
        # action, because the handler may already have had its side effect.
        await renew_action_lease(
            session,
            tenant_id=tenant_id,
            action_id=action_id,
            worker_id=worker_id,
            lease_seconds=settings.worker_lease_seconds,
        )
        await finish_action_execution(
            session,
            tenant_id=tenant_id,
            action_id=action_id,
            result=tool_result.payload if tool_result is not None else None,
            error=error,
            actor=actor,
        )
        if tool_result is not None and tool_result.usage is not None:
            billed = await record_gateway_usage(
                session,
                tenant_id=tenant_id,
                action_id=action_id,
                run_id=None,
                usage=tool_result.usage,
            )
            if billed:
                await record_budget_cost(
                    session,
                    tenant_id=tenant_id,
                    run_id=None,
                    cost_micros=tool_result.usage.cost_micros,
                )
        await session.commit()

    return FAILED if error is not None else SUCCEEDED


async def action_once(
    session_factory: SessionFactory,
    *,
    worker_id: str | None = None,
) -> bool:
    """Reconcile stale actions and execute at most one standalone action."""
    worker = (worker_id or resolve_worker_id())[:100]

    async with session_factory() as session:
        reconciled = await reconcile_stale_actions(session, worker_id=worker)
        await session.commit()
    if reconciled:
        return True

    async with session_factory() as session:
        action = await claim_next_action(
            session,
            worker_id=worker,
            lease_seconds=settings.worker_lease_seconds,
        )
        await session.commit()
        if action is None:
            return False
        action_id, tenant_id = action.id, action.tenant_id

    await execute_action(
        session_factory,
        action_id=action_id,
        tenant_id=tenant_id,
        worker_id=worker,
    )
    return True


async def run_forever(
    session_factory: SessionFactory = SessionLocal,
    *,
    worker_id: str | None = None,
) -> None:
    worker = (worker_id or resolve_worker_id())[:100]
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # pragma: no cover - Windows event loop
            pass

    logger.info("worker %s started", worker)
    try:
        while not stop.is_set():
            try:
                worked_run = await run_once(session_factory, worker_id=worker)
                worked_action = await action_once(session_factory, worker_id=worker)
                worked = worked_run or worked_action
            except Exception:  # one bad run or action must not kill the worker
                logger.exception("worker iteration failed")
                worked = False
            if worked:
                continue
            try:
                await asyncio.wait_for(
                    stop.wait(), timeout=settings.worker_poll_seconds
                )
            except TimeoutError:
                continue
    finally:
        logger.info("worker %s stopped", worker)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.workers.runner")
    parser.add_argument(
        "--once", action="store_true", help="process every due run once and exit"
    )
    parser.add_argument("--worker-id", default=None)
    return parser


async def _main(args: argparse.Namespace) -> None:
    worker = (args.worker_id or resolve_worker_id())[:100]
    init_tracing(None, engine, settings.otel_service_name)
    try:
        if args.once:
            while True:
                worked_run = await run_once(SessionLocal, worker_id=worker)
                worked_action = await action_once(SessionLocal, worker_id=worker)
                if not (worked_run or worked_action):
                    break
        else:
            await run_forever(SessionLocal, worker_id=worker)
    finally:
        shutdown_tracing()
        await close_gateway()
        await engine.dispose()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    args = build_parser().parse_args()
    # A long-lived worker exposes its own scrape endpoint; a ``--once`` run does not, since it
    # starts a background thread and then exits immediately.
    if settings.metrics_enabled and settings.worker_metrics_enabled and not args.once:
        serve_metrics(settings.worker_metrics_port)
    asyncio.run(_main(args))


if __name__ == "__main__":
    main()
