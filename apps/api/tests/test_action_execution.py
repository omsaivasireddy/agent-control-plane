import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.policy import PolicyMode
from app.core.run_states import RunState
from app.core.states import ActionState
from app.core.tooling import ToolContext, ToolUsage
from app.gateway.cache import InMemoryCache
from app.gateway.pricing import PriceTable
from app.gateway.router import Gateway
from app.gateway.runtime import configure_gateway, reset_gateway
from app.models.action import Action
from app.models.action_event import ActionEvent
from app.models.gateway_call import GatewayCall
from app.models.policy import Policy
from app.models.run import Run
from app.models.tenant import Tenant
from app.services.execution import (
    begin_action_execution,
    claim_next_action,
    finish_action_execution,
    reconcile_stale_actions,
)
from app.services.runs import create_run
from app.services.submission import submit_governed_action
from app.services.usage import record_gateway_usage
from app.workers import runner
from app.workers.tools import register_tool
from tests.fakes import FakeProvider, completion

SessionFactory = async_sessionmaker[AsyncSession]


@pytest.fixture(autouse=True)
def _gateway() -> None:
    reset_gateway()
    yield
    reset_gateway()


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
            Policy(tenant_id=tenant_id, tool=tool, mode=mode.value, rules_json={})
        )
        await session.commit()


async def _submit(
    db: SessionFactory,
    tenant_id: uuid.UUID,
    tool: str,
    args: dict,
    key: str,
) -> uuid.UUID:
    async with db() as session:
        result = await submit_governed_action(
            session,
            tenant_id=tenant_id,
            tool=tool,
            args=args,
            idempotency_key=key,
            actor="agent",
        )
        await session.commit()
        return result.action.id


async def _action(db: SessionFactory, action_id: uuid.UUID) -> Action:
    async with db() as session:
        action = await session.get(Action, action_id)
        assert action is not None
        return action


async def _events(db: SessionFactory, action_id: uuid.UUID) -> list[ActionEvent]:
    async with db() as session:
        return list(
            (
                await session.scalars(
                    select(ActionEvent)
                    .where(ActionEvent.action_id == action_id)
                    .order_by(ActionEvent.id)
                )
            ).all()
        )


async def _expire_action_lease(db: SessionFactory, action_id: uuid.UUID) -> None:
    async with db() as session:
        await session.execute(
            update(Action)
            .where(Action.id == action_id)
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()


async def test_worker_executes_an_approved_standalone_action(
    db: SessionFactory,
) -> None:
    tenant_id = await _tenant(db)
    tool = tool_name()
    seen: list[ToolContext] = []

    async def handler(args, context):
        seen.append(context)
        return {"ok": True, "value": args["value"]}

    register_tool(tool, handler)
    await _policy(db, tenant_id, tool, PolicyMode.AUTO_APPROVE)
    action_id = await _submit(db, tenant_id, tool, {"value": 7}, "standalone-1")

    assert await runner.action_once(db, worker_id="w1") is True

    action = await _action(db, action_id)
    assert action.state == ActionState.SUCCEEDED.value
    assert action.result == {"ok": True, "value": 7}
    assert action.error is None
    assert action.locked_by is None
    assert action.lease_expires_at is None
    assert seen[0].tenant_id == tenant_id
    assert seen[0].run_id is None

    events = await _events(db, action_id)
    assert [event.to_state for event in events] == [
        "pending",
        "approved",
        "running",
        "succeeded",
    ]


async def test_failed_handler_records_a_failed_action(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    tool = tool_name()

    async def handler(args, context):
        raise RuntimeError("boom")

    register_tool(tool, handler)
    await _policy(db, tenant_id, tool, PolicyMode.AUTO_APPROVE)
    action_id = await _submit(db, tenant_id, tool, {}, "standalone-fail")

    assert await runner.action_once(db, worker_id="w1") is True

    action = await _action(db, action_id)
    assert action.state == ActionState.FAILED.value
    assert action.result is None
    assert action.error is not None and "RuntimeError: boom" in action.error
    assert action.locked_by is None


async def test_gateway_usage_is_recorded_once(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    provider = FakeProvider(
        "test", [completion(text="answer", input_tokens=10, output_tokens=5)]
    )
    configure_gateway(
        Gateway(
            [provider],
            cache=InMemoryCache(),
            prices=PriceTable({"test-model": {"input": 1.0, "output": 2.0}}),
            retries=1,
        )
    )
    await _policy(db, tenant_id, "llm.complete", PolicyMode.AUTO_APPROVE)
    action_id = await _submit(
        db, tenant_id, "llm.complete", {"prompt": "question"}, "llm-1"
    )

    assert await runner.action_once(db, worker_id="w1") is True

    async with db() as session:
        call = (
            await session.execute(
                select(GatewayCall).where(GatewayCall.action_id == action_id)
            )
        ).scalar_one()
        assert call.tenant_id == tenant_id
        assert call.run_id is None
        assert call.provider == "test"
        assert call.model == "test-model"
        assert call.input_tokens == 10
        assert call.output_tokens == 5
        assert call.cost_micros == 20
        assert call.cached is False
        assert call.attempts == 1

        await record_gateway_usage(
            session,
            tenant_id=tenant_id,
            action_id=action_id,
            run_id=None,
            usage=ToolUsage(
                provider="test",
                model="test-model",
                input_tokens=10,
                output_tokens=5,
                cost_micros=20,
            ),
        )
        await session.commit()

        count = await session.scalar(
            select(func.count())
            .select_from(GatewayCall)
            .where(GatewayCall.action_id == action_id)
        )
        assert count == 1


async def test_run_step_actions_are_not_claimed_as_standalone(
    db: SessionFactory,
) -> None:
    tenant_id = await _tenant(db)
    tool = tool_name()
    calls: list[int] = []

    async def handler(args, context):
        calls.append(args["i"])
        return {"ok": True}

    register_tool(tool, handler)
    await _policy(db, tenant_id, tool, PolicyMode.AUTO_APPROVE)

    async with db() as session:
        result = await create_run(
            session,
            tenant_id=tenant_id,
            steps=[{"tool": tool, "args": {"i": 0}}],
            idempotency_key="run-1",
            actor="agent",
        )
        await session.commit()
        run_id = result.run.id

    async with db() as session:
        await submit_governed_action(
            session,
            tenant_id=tenant_id,
            tool=tool,
            args={"i": 0},
            idempotency_key=f"run:{run_id}:0",
            actor="worker",
            run_id=run_id,
            step_index=0,
        )
        await session.commit()

    assert await runner.action_once(db, worker_id="w1") is False
    assert calls == []

    assert await runner.run_once(db, worker_id="w1") is True
    assert calls == [0]

    async with db() as session:
        run = await session.get(Run, run_id)
        assert run is not None
        assert run.status == RunState.SUCCEEDED.value


async def test_parallel_claims_execute_an_action_once(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    tool = tool_name()
    calls: list[int] = []

    async def handler(args, context):
        calls.append(1)
        return {"ok": True}

    register_tool(tool, handler)
    await _policy(db, tenant_id, tool, PolicyMode.AUTO_APPROVE)
    action_id = await _submit(db, tenant_id, tool, {}, "parallel-1")

    results = await asyncio.gather(
        runner.action_once(db, worker_id="w1"),
        runner.action_once(db, worker_id="w2"),
    )

    assert sum(results) == 1
    assert calls == [1]
    action = await _action(db, action_id)
    assert action.state == ActionState.SUCCEEDED.value


async def test_stale_action_becomes_unknown_without_replay(
    db: SessionFactory,
) -> None:
    tenant_id = await _tenant(db)
    tool = tool_name()
    calls: list[int] = []

    async def handler(args, context):
        calls.append(1)
        return {"ok": True}

    register_tool(tool, handler)
    await _policy(db, tenant_id, tool, PolicyMode.AUTO_APPROVE)
    action_id = await _submit(db, tenant_id, tool, {}, "stale-1")

    async with db() as session:
        claimed = await claim_next_action(
            session, worker_id="w1", lease_seconds=60
        )
        await session.commit()
        assert claimed is not None and claimed.id == action_id

    await _expire_action_lease(db, action_id)

    assert await runner.action_once(db, worker_id="w2") is True
    action = await _action(db, action_id)
    assert action.state == ActionState.UNKNOWN.value
    assert action.locked_by is None
    assert calls == []

    assert await runner.action_once(db, worker_id="w2") is False
    assert (await _action(db, action_id)).state == ActionState.UNKNOWN.value
    assert calls == []


async def test_stale_reconciliation_ignores_run_step_actions(
    db: SessionFactory,
) -> None:
    tenant_id = await _tenant(db)
    tool = tool_name()

    async def handler(args, context):
        return {"ok": True}

    register_tool(tool, handler)
    await _policy(db, tenant_id, tool, PolicyMode.AUTO_APPROVE)

    async with db() as session:
        result = await create_run(
            session,
            tenant_id=tenant_id,
            steps=[{"tool": tool, "args": {}}],
            idempotency_key="run-stale-1",
            actor="agent",
        )
        await session.commit()
        run_id = result.run.id

    async with db() as session:
        submitted = await submit_governed_action(
            session,
            tenant_id=tenant_id,
            tool=tool,
            args={},
            idempotency_key=f"run:{run_id}:0",
            actor="worker",
            run_id=run_id,
            step_index=0,
        )
        await begin_action_execution(
            session,
            tenant_id=tenant_id,
            action_id=submitted.action.id,
            actor="worker:w1",
        )
        await session.commit()
        action_id = submitted.action.id

    await _expire_action_lease(db, action_id)

    async with db() as session:
        assert await reconcile_stale_actions(session, worker_id="w2") == 0
        await session.commit()

    action = await _action(db, action_id)
    assert action.state == ActionState.RUNNING.value
    assert action.run_id == run_id


async def test_late_result_settles_unknown_action_without_double_events(
    db: SessionFactory,
) -> None:
    tenant_id = await _tenant(db)
    tool = tool_name()

    async def handler(args, context):
        return {"ok": True}

    register_tool(tool, handler)
    await _policy(db, tenant_id, tool, PolicyMode.AUTO_APPROVE)
    action_id = await _submit(db, tenant_id, tool, {}, "late-1")

    async with db() as session:
        await claim_next_action(session, worker_id="w1", lease_seconds=60)
        await session.commit()
    await _expire_action_lease(db, action_id)

    async with db() as session:
        assert await reconcile_stale_actions(session, worker_id="w2") == 1
        await session.commit()

    async with db() as session:
        await finish_action_execution(
            session,
            tenant_id=tenant_id,
            action_id=action_id,
            result={"late": True},
            error=None,
            actor="worker:w1",
        )
        await session.commit()

    async with db() as session:
        await finish_action_execution(
            session,
            tenant_id=tenant_id,
            action_id=action_id,
            result={"late": True},
            error=None,
            actor="worker:w1",
        )
        await session.commit()

    action = await _action(db, action_id)
    assert action.state == ActionState.SUCCEEDED.value
    assert action.result == {"late": True}

    events = await _events(db, action_id)
    assert [event.to_state for event in events] == [
        "pending",
        "approved",
        "running",
        "unknown",
        "succeeded",
    ]
