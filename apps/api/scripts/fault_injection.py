"""Three-arm fault-injection differential: what a governed ledger actually buys you.

Run from ``apps/api`` against a migrated local Postgres:

    python -m scripts.fault_injection

The same synthetic agent workload is run against three implementations of "perform a side
effect exactly once, even when deliveries are duplicated or a worker dies":

- ``naive``: retry the handler on every delivery, no duplicate detection.
- ``in_memory``: a process-local set of completed keys. It collapses duplicate deliveries but
  forgets everything when the process restarts.
- ``control_plane``: the real ledger, state machine, lease, reconciliation and audit path used
  by ``app.workers.runner``.

Faults are injected exhaustively, not sampled: every item is delivered under every fault. A
simulated crash is an exception at a named point, exactly as the test suite models a dead worker
(AGENTS.md forbids waiting for a real lease timeout). The action's lease is expired directly.

The effect is a row in ``bench.effects`` (a disposable benchmark schema, not application
schema). ``duplicate`` therefore means the handler really ran twice and both writes committed.
The headline is the tradeoff, not a victory lap:

- the control plane has zero duplicate side effects in every fault mode;
- the price is that a crash after "running" but before the outcome is surfaced as ``unknown``
  and never replayed, so a pre-handler crash leaves the work unapplied until a human reconciles.

Exit code is non-zero if the control plane arm ever duplicates an effect or silently loses one.
"""

import argparse
import asyncio
import contextvars
import json
import random
import time
import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from enum import StrEnum

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import SessionLocal, engine
from app.core.policy import PolicyMode
from app.core.states import ActionState
from app.core.tooling import ToolContext
from app.models.policy import Policy
from app.models.tenant import Tenant
from app.services.execution import (
    begin_action_execution,
    finish_action_execution,
    reconcile_stale_actions,
)
from app.services.ledger import InvalidTransition
from app.services.submission import submit_governed_action
from app.workers.tools import invoke_tool, register_tool

SessionFactory = async_sessionmaker[AsyncSession]
TOOL = "bench.effect"
SCHEMA = "bench"


class Arm(StrEnum):
    NAIVE = "naive"
    IN_MEMORY = "in_memory"
    CONTROL_PLANE = "control_plane"


class Fault(StrEnum):
    NONE = "none"
    CRASH_PRE = "crash_pre_handler"
    CRASH_POST = "crash_post_handler"
    DUPLICATE = "duplicate_submit"
    CRASH_MIXED = "crash_mixed"


class SimulatedCrash(Exception):
    """A worker died at a named point. The delivery is retried, as an at-least-once queue would."""


@dataclass(frozen=True, slots=True)
class EffectTag:
    """One handler invocation: which benchmark run, arm, fault, item and delivery it belongs to."""

    bench_run: str
    arm: str
    fault: str
    item: int
    delivery: int

    @property
    def key(self) -> str:
        return f"cp:{self.bench_run}:{self.fault}:{self.item}"


@dataclass(frozen=True, slots=True)
class CellResult:
    arm: str
    fault: str
    items: int
    effects: int
    duplicated_items: int
    extra_effects: int
    no_effect_items: int
    unknown: int
    p95_ms: float


@dataclass(frozen=True, slots=True)
class ExperimentResult:
    bench_run: str
    seed: int
    items: int
    cells: tuple[CellResult, ...]
    duplicate_side_effects_avoided: int

    @property
    def control_plane_duplicates(self) -> int:
        return sum(
            cell.duplicated_items
            for cell in self.cells
            if cell.arm == Arm.CONTROL_PLANE.value
        )

    @property
    def control_plane_silent_loss(self) -> int:
        return sum(
            max(0, cell.no_effect_items - cell.unknown)
            for cell in self.cells
            if cell.arm == Arm.CONTROL_PLANE.value
        )

    @property
    def ok(self) -> bool:
        return self.control_plane_duplicates == 0 and self.control_plane_silent_loss == 0


_CURRENT_TAG: contextvars.ContextVar[EffectTag | None] = contextvars.ContextVar(
    "acp_bench_effect", default=None
)


async def _write_effect(session_factory: SessionFactory, tag: EffectTag) -> None:
    async with session_factory() as session:
        await session.execute(
            text(
                "insert into bench.effects (run_id, arm, fault, item, delivery) "
                "values (:run_id, :arm, :fault, :item, :delivery)"
            ),
            {
                "run_id": tag.bench_run,
                "arm": tag.arm,
                "fault": tag.fault,
                "item": tag.item,
                "delivery": tag.delivery,
            },
        )
        await session.commit()


class _DedupeInstance:
    """One process lifetime of an in-memory dedupe set."""

    def __init__(self) -> None:
        self.seen: set[str] = set()
        self.lock = asyncio.Lock()


class NaiveDeliverer:
    """Retries the handler on every delivery. No duplicate detection, no persistence."""

    def __init__(self, session_factory: SessionFactory) -> None:
        self.session_factory = session_factory

    def restart(self) -> None:
        return None

    async def __call__(self, tag: EffectTag, crash_point: str | None) -> None:
        if crash_point == "intent":
            raise SimulatedCrash()
        await _write_effect(self.session_factory, tag)
        if crash_point == "handler":
            raise SimulatedCrash()


class InMemoryDeliverer:
    """Collapses duplicates inside one process; a restart loses the set and replays the work."""

    def __init__(self, session_factory: SessionFactory) -> None:
        self.session_factory = session_factory
        self.instance = _DedupeInstance()

    def restart(self) -> None:
        self.instance = _DedupeInstance()

    async def __call__(self, tag: EffectTag, crash_point: str | None) -> None:
        async with self.instance.lock:
            if tag.key in self.instance.seen:
                return
            if crash_point == "intent":
                raise SimulatedCrash()
            await _write_effect(self.session_factory, tag)
            self.instance.seen.add(tag.key)
            if crash_point == "handler":
                raise SimulatedCrash()


class ControlPlaneDeliverer:
    """The real ledger path: submit, commit intent, run the handler, record the outcome."""

    def __init__(self, session_factory: SessionFactory, tenant_id: uuid.UUID) -> None:
        self.session_factory = session_factory
        self.tenant_id = tenant_id

    def restart(self) -> None:
        return None

    async def __call__(self, tag: EffectTag, crash_point: str | None) -> None:
        async with self.session_factory() as session:
            result = await submit_governed_action(
                session,
                tenant_id=self.tenant_id,
                tool=TOOL,
                args={"item": tag.item},
                idempotency_key=tag.key,
                actor="agent",
            )
            await session.commit()
            action_id = result.action.id
            state = ActionState(result.action.state)

        if state is ActionState.PENDING:
            raise RuntimeError("bench.effect policy was not auto-approving")

        if state is ActionState.APPROVED:
            try:
                async with self.session_factory() as session:
                    await begin_action_execution(
                        session,
                        tenant_id=self.tenant_id,
                        action_id=action_id,
                        actor="bench",
                    )
                    lease = (
                        "now() - interval '1 second'"
                        if crash_point
                        else "now() + interval '60 seconds'"
                    )
                    await session.execute(
                        text(
                            "update actions set locked_by = :worker, "
                            f"lease_expires_at = {lease} where id = :action_id"
                        ),
                        {"worker": "bench", "action_id": action_id},
                    )
                    await session.commit()
            except InvalidTransition:
                # Another delivery claimed and started it; this one is a duplicate.
                return

            if crash_point == "intent":
                raise SimulatedCrash()

            token = _CURRENT_TAG.set(tag)
            try:
                await invoke_tool(
                    TOOL,
                    {"item": tag.item},
                    context=ToolContext(
                        tenant_id=self.tenant_id,
                        action_id=action_id,
                        run_id=None,
                        actor="bench",
                    ),
                )
            finally:
                _CURRENT_TAG.reset(token)
            if crash_point == "handler":
                raise SimulatedCrash()

            async with self.session_factory() as session:
                await finish_action_execution(
                    session,
                    tenant_id=self.tenant_id,
                    action_id=action_id,
                    result={"ok": True},
                    error=None,
                    actor="bench",
                )
                await session.commit()
            return

        if state is ActionState.RUNNING:
            # The owning worker died. Reconciliation moves it to unknown; it is never replayed.
            async with self.session_factory() as session:
                await reconcile_stale_actions(session, worker_id="bench", limit=10_000)
                await session.commit()
            return

        # unknown, succeeded, failed, rejected or blocked: a retry never executes it again.


def _crash_point(fault: Fault, item: int, seed: int) -> str | None:
    if fault is Fault.CRASH_PRE:
        return "intent"
    if fault is Fault.CRASH_POST:
        return "handler"
    if fault is Fault.CRASH_MIXED:
        rng = random.Random(seed * 100_000 + item)
        return "intent" if rng.random() < 0.5 else "handler"
    return None


def _make_deliverer(
    arm: Arm, session_factory: SessionFactory, tenant_id: uuid.UUID
) -> NaiveDeliverer | InMemoryDeliverer | ControlPlaneDeliverer:
    if arm is Arm.NAIVE:
        return NaiveDeliverer(session_factory)
    if arm is Arm.IN_MEMORY:
        return InMemoryDeliverer(session_factory)
    return ControlPlaneDeliverer(session_factory, tenant_id)


def _tag(bench_run: str, arm: Arm, fault: Fault, item: int, delivery: int) -> EffectTag:
    return EffectTag(
        bench_run=bench_run,
        arm=arm.value,
        fault=fault.value,
        item=item,
        delivery=delivery,
    )


async def _run_item(
    deliverer: NaiveDeliverer | InMemoryDeliverer | ControlPlaneDeliverer,
    *,
    bench_run: str,
    arm: Arm,
    fault: Fault,
    item: int,
    seed: int,
    timings: list[float],
) -> None:
    started = time.perf_counter()
    try:
        if fault is Fault.DUPLICATE:
            await asyncio.gather(
                deliverer(_tag(bench_run, arm, fault, item, 0), None),
                deliverer(_tag(bench_run, arm, fault, item, 1), None),
            )
        elif fault in (Fault.CRASH_PRE, Fault.CRASH_POST, Fault.CRASH_MIXED):
            crash_point = _crash_point(fault, item, seed)
            try:
                await deliverer(_tag(bench_run, arm, fault, item, 0), crash_point)
            except SimulatedCrash:
                pass
            deliverer.restart()
            await deliverer(_tag(bench_run, arm, fault, item, 1), None)
        else:
            await deliverer(_tag(bench_run, arm, fault, item, 0), None)
    finally:
        timings.append(time.perf_counter() - started)


def _p95_ms(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return round(ordered[round(0.95 * (len(ordered) - 1))] * 1000, 2)


async def reset_effects_table(session_factory: SessionFactory) -> None:
    """Create the disposable benchmark schema/table and empty it for a new run."""
    async with session_factory() as session:
        await session.execute(text(f"create schema if not exists {SCHEMA}"))
        await session.execute(
            text(
                f"""
                create table if not exists {SCHEMA}.effects (
                    id bigserial primary key,
                    run_id text not null,
                    arm text not null,
                    fault text not null,
                    item integer not null,
                    delivery integer not null,
                    at timestamptz not null default now()
                )
                """
            )
        )
        await session.execute(text(f"truncate {SCHEMA}.effects"))
        await session.commit()


async def drop_effects_table(session_factory: SessionFactory) -> None:
    """Remove the benchmark schema so ``alembic check`` stays clean."""
    async with session_factory() as session:
        await session.execute(text(f"drop schema if exists {SCHEMA} cascade"))
        await session.commit()


async def create_bench_tenant(session_factory: SessionFactory) -> uuid.UUID:
    async with session_factory() as session:
        tenant = Tenant(name=f"faultbench-{uuid.uuid4().hex[:8]}")
        session.add(tenant)
        await session.flush()
        session.add(
            Policy(
                tenant_id=tenant.id,
                tool=TOOL,
                mode=PolicyMode.AUTO_APPROVE.value,
                rules_json={},
            )
        )
        await session.commit()
        return tenant.id


async def _collect(
    session_factory: SessionFactory,
    *,
    tenant_id: uuid.UUID,
    bench_run: str,
    arms: Sequence[Arm],
    faults: Sequence[Fault],
    items: int,
    timings: dict[tuple[str, str], list[float]],
) -> tuple[CellResult, ...]:
    async with session_factory() as session:
        effect_rows = (
            await session.execute(
                text(
                    f"select arm, fault, item, count(*) as n from {SCHEMA}.effects "
                    "where run_id = :run_id group by arm, fault, item"
                ),
                {"run_id": bench_run},
            )
        ).all()
        state_rows = (
            await session.execute(
                text(
                    "select split_part(idempotency_key, ':', 3) as fault, state, count(*) as n "
                    "from actions where tenant_id = :tenant_id "
                    "and idempotency_key like :prefix group by 1, 2"
                ),
                {"tenant_id": tenant_id, "prefix": f"cp:{bench_run}:%"},
            )
        ).all()

    counts = {(row.arm, row.fault, int(row.item)): int(row.n) for row in effect_rows}
    unknown = defaultdict(int)
    for row in state_rows:
        if row.state == ActionState.UNKNOWN.value:
            unknown[row.fault] = int(row.n)

    cells: list[CellResult] = []
    for fault in faults:
        for arm in arms:
            effects = [counts.get((arm.value, fault.value, item), 0) for item in range(items)]
            cells.append(
                CellResult(
                    arm=arm.value,
                    fault=fault.value,
                    items=items,
                    effects=sum(effects),
                    duplicated_items=sum(1 for n in effects if n > 1),
                    extra_effects=sum(n - 1 for n in effects if n > 1),
                    no_effect_items=sum(1 for n in effects if n == 0),
                    unknown=unknown.get(fault.value, 0) if arm is Arm.CONTROL_PLANE else 0,
                    p95_ms=_p95_ms(timings.get((arm.value, fault.value), [])),
                )
            )
    return tuple(cells)


async def run_experiment(
    session_factory: SessionFactory,
    *,
    tenant_id: uuid.UUID,
    items: int = 100,
    seed: int = 0,
    arms: Sequence[Arm] = tuple(Arm),
    faults: Sequence[Fault] = tuple(Fault),
) -> ExperimentResult:
    """Run every (fault, arm) cell over ``items`` independent work items."""
    bench_run = uuid.uuid4().hex
    await reset_effects_table(session_factory)

    async def handler(args, context) -> dict[str, bool]:
        tag = _CURRENT_TAG.get()
        if tag is None:
            raise RuntimeError("bench.effect ran outside a tagged delivery")
        await _write_effect(session_factory, tag)
        return {"ok": True}

    register_tool(TOOL, handler)

    timings: dict[tuple[str, str], list[float]] = defaultdict(list)
    for fault in faults:
        for arm in arms:
            deliverer = _make_deliverer(arm, session_factory, tenant_id)
            for item in range(items):
                await _run_item(
                    deliverer,
                    bench_run=bench_run,
                    arm=arm,
                    fault=fault,
                    item=item,
                    seed=seed,
                    timings=timings[(arm.value, fault.value)],
                )

    cells = await _collect(
        session_factory,
        tenant_id=tenant_id,
        bench_run=bench_run,
        arms=arms,
        faults=faults,
        items=items,
        timings=timings,
    )
    naive_duplicates = sum(
        cell.duplicated_items
        for cell in cells
        if cell.arm == Arm.NAIVE.value
        and cell.fault in (Fault.CRASH_POST.value, Fault.DUPLICATE.value)
    )
    return ExperimentResult(
        bench_run=bench_run,
        seed=seed,
        items=items,
        cells=cells,
        duplicate_side_effects_avoided=naive_duplicates,
    )


def _print_table(result: ExperimentResult) -> None:
    header = (
        f"{'fault':<20}{'arm':<15}{'items':>6}{'effects':>8}{'dup':>5}"
        f"{'extra':>7}{'noeff':>6}{'unknown':>8}{'p95ms':>8}"
    )
    print(header)
    print("-" * len(header))
    for cell in result.cells:
        print(
            f"{cell.fault:<20}{cell.arm:<15}{cell.items:>6}{cell.effects:>8}"
            f"{cell.duplicated_items:>5}{cell.extra_effects:>7}{cell.no_effect_items:>6}"
            f"{cell.unknown:>8}{cell.p95_ms:>8.2f}"
        )


def _print_summary(result: ExperimentResult) -> None:
    print()
    print(f"bench run {result.bench_run}  seed={result.seed}  items/cell={result.items}")
    print(
        f"control plane duplicate side effects: {result.control_plane_duplicates} "
        f"(silent losses: {result.control_plane_silent_loss})"
    )
    print(
        "duplicate side effects the naive retry loop would have produced "
        f"on crash-after-handler + duplicate-delivery: "
        f"{result.duplicate_side_effects_avoided}"
    )
    print()
    print(
        "tradeoff: the control plane turns ambiguity into `unknown`, not into a retry. "
        "A crash after intent but before the handler leaves the work unapplied until a human "
        "reconciles; a crash after the handler leaves one effect and an `unknown` action."
    )


async def _main(args: argparse.Namespace) -> int:
    try:
        tenant_id = await create_bench_tenant(SessionLocal)
        result = await run_experiment(
            SessionLocal,
            tenant_id=tenant_id,
            items=args.items,
            seed=args.seed,
        )
        _print_table(result)
        _print_summary(result)
        if args.json:
            print()
            print(
                json.dumps(
                    {
                        "bench_run": result.bench_run,
                        "seed": result.seed,
                        "items": result.items,
                        "control_plane_duplicates": result.control_plane_duplicates,
                        "control_plane_silent_loss": result.control_plane_silent_loss,
                        "duplicate_side_effects_avoided": (
                            result.duplicate_side_effects_avoided
                        ),
                        "cells": [asdict(cell) for cell in result.cells],
                    },
                    indent=2,
                )
            )
        return 0 if result.ok else 1
    finally:
        if not args.keep_effects:
            await drop_effects_table(SessionLocal)
        await engine.dispose()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m scripts.fault_injection")
    parser.add_argument("--items", type=int, default=100, help="items per (fault, arm) cell")
    parser.add_argument("--seed", type=int, default=0, help="seed for crash_mixed")
    parser.add_argument("--json", action="store_true", help="also print a JSON summary")
    parser.add_argument(
        "--keep-effects",
        action="store_true",
        help="keep the bench schema for inspection (drop it before `alembic check`)",
    )
    return parser


def main() -> None:
    raise SystemExit(asyncio.run(_main(build_parser().parse_args())))


if __name__ == "__main__":
    main()
