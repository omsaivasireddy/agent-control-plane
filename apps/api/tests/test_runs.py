import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.policy import PolicyMode
from app.core.run_states import RunState
from app.core.states import ActionState
from app.models.action import Action
from app.models.policy import Policy
from app.models.run import Run
from app.models.run_event import RunEvent
from app.models.tenant import Tenant
from app.services.approvals import decide_action
from app.services.runs import (
    InvalidRunTransition,
    RunIdempotencyConflict,
    cancel_run,
    claim_next_run,
    create_run,
)
from app.workers import runner
from app.workers.tools import register_tool

SessionFactory = async_sessionmaker[AsyncSession]


class SimulatedCrash(BaseException):
    """Stands in for the process dying. BaseException is not caught by the worker."""


def tool_name(prefix: str = "tool") -> str:
    return f"{prefix}.{uuid.uuid4().hex[:8]}"


async def _tenant(db: SessionFactory, name: str = "acme") -> uuid.UUID:
    async with db() as session:
        tenant = Tenant(name=name)
        session.add(tenant)
        await session.commit()
        return tenant.id


async def _policy(
    db: SessionFactory, tenant_id: uuid.UUID, tool: str, mode: PolicyMode
) -> None:
    async with db() as session:
        session.add(
            Policy(
                tenant_id=tenant_id,
                tool=tool,
                mode=mode.value,
                rules_json={},
            )
        )
        await session.commit()


async def _create_run(
    db: SessionFactory,
    tenant_id: uuid.UUID,
    steps: list[dict],
    *,
    key: str = "run-1",
) -> uuid.UUID:
    async with db() as session:
        result = await create_run(
            session,
            tenant_id=tenant_id,
            steps=steps,
            idempotency_key=key,
            actor="agent",
        )
        await session.commit()
        return result.run.id


async def _run(db: SessionFactory, run_id: uuid.UUID) -> Run:
    async with db() as session:
        run = await session.get(Run, run_id)
        assert run is not None
        return run


async def _run_actions(db: SessionFactory, run_id: uuid.UUID) -> list[Action]:
    async with db() as session:
        return list(
            (
                await session.scalars(
                    select(Action)
                    .where(Action.run_id == run_id)
                    .order_by(Action.step_index)
                )
            ).all()
        )


async def _expire_lease(db: SessionFactory, run_id: uuid.UUID) -> None:
    async with db() as session:
        await session.execute(
            update(Run)
            .where(Run.id == run_id)
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()


async def test_worker_executes_a_run_to_completion(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    tool = tool_name("echo")
    calls: list[int] = []

    async def handler(args, context):
        calls.append(args["i"])
        return {"ok": True}

    register_tool(tool, handler)
    await _policy(db, tenant_id, tool, PolicyMode.AUTO_APPROVE)

    run_id = await _create_run(
        db, tenant_id, [{"tool": tool, "args": {"i": i}} for i in range(3)]
    )

    assert await runner.run_once(db, worker_id="w1") is True

    run = await _run(db, run_id)
    assert run.status == RunState.SUCCEEDED.value
    assert run.next_step == 3
    assert run.locked_by is None
    assert calls == [0, 1, 2]

    actions = await _run_actions(db, run_id)
    assert [action.state for action in actions] == ["succeeded"] * 3
    assert [action.step_index for action in actions] == [0, 1, 2]

    async with db() as session:
        events = (
            await session.scalars(
                select(RunEvent).where(RunEvent.run_id == run_id).order_by(RunEvent.id)
            )
        ).all()
    assert [(event.from_state, event.to_state) for event in events] == [
        (None, "pending"),
        ("pending", "running"),
        ("running", "succeeded"),
    ]

    # Nothing is due any more: a second poll does not execute anything again.
    assert await runner.run_once(db, worker_id="w2") is False
    assert calls == [0, 1, 2]


async def test_run_waits_for_approval_then_resumes(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    tool = tool_name("gated")
    calls: list[str] = []

    async def handler(args, context):
        calls.append("called")
        return {"ok": True}

    register_tool(tool, handler)

    run_id = await _create_run(db, tenant_id, [{"tool": tool, "args": {"x": 1}}])

    assert await runner.run_once(db, worker_id="w1") is True
    run = await _run(db, run_id)
    assert run.status == RunState.WAITING_APPROVAL.value
    assert run.locked_by is None
    assert calls == []
    actions = await _run_actions(db, run_id)
    assert len(actions) == 1 and actions[0].state == "pending"

    async with db() as session:
        await decide_action(
            session,
            tenant_id=tenant_id,
            action_id=actions[0].id,
            decision=ActionState.APPROVED,
            args_digest=actions[0].args_digest,
            decided_by="api_key:approver",
        )
        await session.commit()

    run = await _run(db, run_id)
    assert run.status == RunState.RUNNING.value
    assert run.lease_expires_at is None

    assert await runner.run_once(db, worker_id="w2") is True
    run = await _run(db, run_id)
    assert run.status == RunState.SUCCEEDED.value
    assert calls == ["called"]


async def test_rejected_step_fails_the_run(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    tool = tool_name("reject")

    async def handler(args, context):
        return {}

    register_tool(tool, handler)

    run_id = await _create_run(db, tenant_id, [{"tool": tool, "args": {}}])
    await runner.run_once(db, worker_id="w1")
    actions = await _run_actions(db, run_id)

    async with db() as session:
        await decide_action(
            session,
            tenant_id=tenant_id,
            action_id=actions[0].id,
            decision=ActionState.REJECTED,
            args_digest=actions[0].args_digest,
            decided_by="api_key:approver",
        )
        await session.commit()

    run = await _run(db, run_id)
    assert run.status == RunState.FAILED.value
    assert "rejected" in (run.error or "")
    assert await runner.run_once(db, worker_id="w2") is False


async def test_blocked_step_stops_the_run(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    tool = tool_name("blocked")
    calls: list[str] = []

    async def handler(args, context):
        calls.append("called")
        return {}

    register_tool(tool, handler)
    await _policy(db, tenant_id, tool, PolicyMode.BLOCK)

    run_id = await _create_run(
        db,
        tenant_id,
        [{"tool": tool, "args": {}}, {"tool": tool, "args": {}}],
    )

    assert await runner.run_once(db, worker_id="w1") is True
    run = await _run(db, run_id)
    assert run.status == RunState.BLOCKED.value
    assert run.next_step == 0
    assert calls == []
    actions = await _run_actions(db, run_id)
    assert len(actions) == 1 and actions[0].state == "blocked"


async def test_handler_failure_stops_at_the_failed_step(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    tool = tool_name("fails")
    calls: list[int] = []

    async def handler(args, context):
        calls.append(args["i"])
        raise RuntimeError("boom")

    register_tool(tool, handler)
    await _policy(db, tenant_id, tool, PolicyMode.AUTO_APPROVE)

    run_id = await _create_run(
        db, tenant_id, [{"tool": tool, "args": {"i": 0}}, {"tool": tool, "args": {"i": 1}}]
    )

    assert await runner.run_once(db, worker_id="w1") is True

    run = await _run(db, run_id)
    assert run.status == RunState.FAILED.value
    assert "RuntimeError: boom" in (run.error or "")
    assert calls == [0]
    actions = await _run_actions(db, run_id)
    assert len(actions) == 1
    assert actions[0].state == "failed"
    assert "boom" in (actions[0].error or "")


async def test_crash_between_steps_resumes_without_replaying(
    db: SessionFactory, monkeypatch
) -> None:
    tenant_id = await _tenant(db)
    tool = tool_name("resume")
    calls: list[int] = []

    async def handler(args, context):
        calls.append(args["i"])
        return {"ok": True}

    register_tool(tool, handler)
    await _policy(db, tenant_id, tool, PolicyMode.AUTO_APPROVE)

    run_id = await _create_run(
        db, tenant_id, [{"tool": tool, "args": {"i": i}} for i in range(3)]
    )

    original = runner.submit_governed_action
    submissions = {"count": 0}

    async def crash_on_second_step(*args, **kwargs):
        submissions["count"] += 1
        if submissions["count"] == 2:
            raise SimulatedCrash
        return await original(*args, **kwargs)

    monkeypatch.setattr(runner, "submit_governed_action", crash_on_second_step)

    with pytest.raises(SimulatedCrash):
        await runner.run_once(db, worker_id="w1")

    run = await _run(db, run_id)
    assert run.status == RunState.RUNNING.value
    assert run.next_step == 1
    assert calls == [0]

    await _expire_lease(db, run_id)
    monkeypatch.setattr(runner, "submit_governed_action", original)

    assert await runner.run_once(db, worker_id="w2") is True

    run = await _run(db, run_id)
    assert run.status == RunState.SUCCEEDED.value
    assert run.next_step == 3
    # Every step ran exactly once, including the one completed before the crash.
    assert calls == [0, 1, 2]


async def test_crash_during_handler_is_not_replayed(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    tool = tool_name("ambiguous")
    calls: list[int] = []

    async def handler(args, context):
        calls.append(args["i"])
        raise SimulatedCrash

    register_tool(tool, handler)
    await _policy(db, tenant_id, tool, PolicyMode.AUTO_APPROVE)

    run_id = await _create_run(
        db, tenant_id, [{"tool": tool, "args": {"i": 0}}, {"tool": tool, "args": {"i": 1}}]
    )

    with pytest.raises(SimulatedCrash):
        await runner.run_once(db, worker_id="w1")
    assert calls == [0]

    actions = await _run_actions(db, run_id)
    assert len(actions) == 1 and actions[0].state == "running"
    run = await _run(db, run_id)
    assert run.next_step == 0

    await _expire_lease(db, run_id)
    assert await runner.run_once(db, worker_id="w2") is True

    run = await _run(db, run_id)
    assert run.status == RunState.UNKNOWN.value
    actions = await _run_actions(db, run_id)
    assert actions[0].state == "unknown"
    # The handler may already have had its side effect, so it is never called again.
    assert calls == [0]


async def test_cancel_waiting_run_rejects_the_pending_step(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    run_id = await _create_run(db, tenant_id, [{"tool": "gated.cancel", "args": {}}])

    assert await runner.run_once(db, worker_id="w1") is True
    actions = await _run_actions(db, run_id)
    assert actions[0].state == "pending"

    async with db() as session:
        run = await cancel_run(
            session, tenant_id=tenant_id, run_id=run_id, actor="agent"
        )
        await session.commit()
        assert run.status == RunState.CANCELED.value

    # The pending step must leave the approval queue with the run it belongs to.
    actions = await _run_actions(db, run_id)
    assert actions[0].state == "rejected"
    assert await runner.run_once(db, worker_id="w2") is False


async def test_cancel_running_run_is_a_conflict(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    run_id = await _create_run(db, tenant_id, [{"tool": "busy", "args": {}}])

    async with db() as session:
        claimed = await claim_next_run(session, worker_id="w1", lease_seconds=60)
        await session.commit()
        assert claimed is not None and claimed.id == run_id

    async with db() as session:
        with pytest.raises(InvalidRunTransition):
            await cancel_run(
                session, tenant_id=tenant_id, run_id=run_id, actor="agent"
            )


async def test_two_workers_claim_different_runs(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    first = await _create_run(db, tenant_id, [{"tool": "t", "args": {}}], key="a")
    second = await _create_run(db, tenant_id, [{"tool": "t", "args": {}}], key="b")

    async def claim(worker: str) -> uuid.UUID | None:
        async with db() as session:
            run = await claim_next_run(session, worker_id=worker, lease_seconds=60)
            await session.commit()
            return run.id if run is not None else None

    claimed = await asyncio.gather(claim("w1"), claim("w2"))

    assert None not in claimed
    assert set(claimed) == {first, second}


async def test_one_run_is_claimed_by_exactly_one_worker(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    run_id = await _create_run(db, tenant_id, [{"tool": "t", "args": {}}])

    async def claim(worker: str) -> uuid.UUID | None:
        async with db() as session:
            run = await claim_next_run(session, worker_id=worker, lease_seconds=60)
            await session.commit()
            return run.id if run is not None else None

    claimed = await asyncio.gather(claim("w1"), claim("w2"), claim("w3"))

    assert claimed.count(run_id) == 1
    assert claimed.count(None) == 2

    async with db() as session:
        stored = await session.get(Run, run_id)
        assert stored is not None
        assert stored.attempts == 1
        assert stored.locked_by is not None


async def test_create_run_is_idempotent_per_plan(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    steps = [{"tool": "email.send", "args": {"to": "ops@example.com"}}]

    async with db() as session:
        first = await create_run(
            session, tenant_id=tenant_id, steps=steps, idempotency_key="same", actor="agent"
        )
        await session.commit()
    async with db() as session:
        again = await create_run(
            session, tenant_id=tenant_id, steps=steps, idempotency_key="same", actor="agent"
        )
        await session.commit()

    assert first.created is True
    assert again.created is False
    assert again.run.id == first.run.id

    async with db() as session:
        with pytest.raises(RunIdempotencyConflict):
            await create_run(
                session,
                tenant_id=tenant_id,
                steps=[{"tool": "wire.transfer", "args": {}}],
                idempotency_key="same",
                actor="agent",
            )


async def test_same_run_key_is_independent_per_tenant(db: SessionFactory) -> None:
    first_tenant = await _tenant(db, "first")
    second_tenant = await _tenant(db, "second")
    steps = [{"tool": "email.send", "args": {}}]

    async with db() as session:
        first = await create_run(
            session,
            tenant_id=first_tenant,
            steps=steps,
            idempotency_key="shared",
            actor="agent",
        )
        second = await create_run(
            session,
            tenant_id=second_tenant,
            steps=steps,
            idempotency_key="shared",
            actor="agent",
        )
        await session.commit()

    assert first.run.id != second.run.id
