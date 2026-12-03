import asyncio
import uuid
from collections.abc import Iterator

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.policy import PolicyMode
from app.core.ratelimit import (
    InMemoryRateLimiter,
    configure_rate_limiter,
    reset_rate_limiter,
)
from app.core.roles import Role
from app.core.run_states import RunState
from app.core.security import generate_api_key, hash_api_key
from app.core.states import ActionState
from app.core.tooling import ToolUsage
from app.models.action import Action
from app.models.action_event import ActionEvent
from app.models.api_key import ApiKey
from app.models.budget import Budget
from app.models.policy import Policy
from app.models.run import Run
from app.models.run_event import RunEvent
from app.models.tenant import Tenant
from app.services.budgets import (
    SCOPE_TENANT,
    BudgetExceeded,
    get_run_budget,
    get_tenant_budget,
    record_budget_cost,
    reserve_budget_action,
    set_tenant_budget,
    view_of,
)
from app.services.runs import RunIdempotencyConflict, create_run
from app.services.submission import submit_governed_action
from app.services.usage import record_gateway_usage
from app.workers import runner
from app.workers.tools import register_tool

SessionFactory = async_sessionmaker[AsyncSession]


def tool_name(prefix: str = "budget") -> str:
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


async def _set_tenant_budget(
    db: SessionFactory,
    tenant_id: uuid.UUID,
    *,
    limit_micros: int | None,
    limit_actions: int | None,
) -> None:
    async with db() as session:
        await set_tenant_budget(
            session,
            tenant_id=tenant_id,
            limit_micros=limit_micros,
            limit_actions=limit_actions,
        )
        await session.commit()


async def _try_reserve(
    db: SessionFactory, tenant_id: uuid.UUID, run_id: uuid.UUID | None = None
) -> bool:
    async with db() as session:
        try:
            await reserve_budget_action(session, tenant_id=tenant_id, run_id=run_id)
        except BudgetExceeded:
            await session.rollback()
            return False
        await session.commit()
        return True


async def _create_run(
    db: SessionFactory,
    tenant_id: uuid.UUID,
    steps: list[dict] | None = None,
    *,
    key: str = "run-1",
    limit_micros: int | None = None,
    limit_actions: int | None = None,
) -> uuid.UUID:
    async with db() as session:
        result = await create_run(
            session,
            tenant_id=tenant_id,
            steps=steps or [{"tool": "echo", "args": {}}],
            idempotency_key=key,
            actor="agent",
            limit_micros=limit_micros,
            limit_actions=limit_actions,
        )
        await session.commit()
        return result.run.id


async def _submit(
    db: SessionFactory, tenant_id: uuid.UUID, tool: str, key: str
) -> uuid.UUID:
    async with db() as session:
        result = await submit_governed_action(
            session,
            tenant_id=tenant_id,
            tool=tool,
            args={},
            idempotency_key=key,
            actor="agent",
        )
        await session.commit()
        return result.action.id


async def _key(db: SessionFactory, tenant_id: uuid.UUID, role: Role) -> str:
    raw_key = generate_api_key()
    async with db() as session:
        session.add(
            ApiKey(
                tenant_id=tenant_id,
                name=f"{role.value}-key",
                key_hash=hash_api_key(raw_key),
                role=role.value,
            )
        )
        await session.commit()
    return raw_key


def _auth(raw_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {raw_key}"}


@pytest.fixture
def limited(limit: int = 2, window: int = 60) -> Iterator[None]:
    """Swap in the in-memory limiter and restore the process-wide one after the test."""
    reset_rate_limiter()
    configure_rate_limiter(InMemoryRateLimiter(limit=limit, window_seconds=window))
    try:
        yield
    finally:
        reset_rate_limiter()


def test_view_of_reports_remaining() -> None:
    budget = Budget(
        tenant_id=uuid.uuid4(),
        scope=SCOPE_TENANT,
        limit_micros=100,
        limit_actions=3,
        spent_micros=40,
        spent_actions=1,
    )
    view = view_of(budget, scope=SCOPE_TENANT)
    assert view.remaining_micros == 60
    assert view.remaining_actions == 2

    unlimited = view_of(None, scope=SCOPE_TENANT)
    assert unlimited.remaining_micros is None
    assert unlimited.remaining_actions is None
    assert unlimited.spent_micros == 0


async def test_tenant_action_budget_blocks_when_exhausted(
    db: SessionFactory,
) -> None:
    tenant_id = await _tenant(db)
    await _set_tenant_budget(db, tenant_id, limit_micros=None, limit_actions=2)

    assert await _try_reserve(db, tenant_id) is True
    assert await _try_reserve(db, tenant_id) is True
    assert await _try_reserve(db, tenant_id) is False

    async with db() as session:
        budget = await get_tenant_budget(session, tenant_id=tenant_id)
    assert budget is not None
    assert budget.spent_actions == 2


async def test_cost_budget_blocks_after_spend_reaches_limit(
    db: SessionFactory,
) -> None:
    tenant_id = await _tenant(db)
    await _set_tenant_budget(db, tenant_id, limit_micros=100, limit_actions=None)

    assert await _try_reserve(db, tenant_id) is True
    async with db() as session:
        await record_budget_cost(
            session, tenant_id=tenant_id, run_id=None, cost_micros=100
        )
        await session.commit()

    assert await _try_reserve(db, tenant_id) is False
    async with db() as session:
        budget = await get_tenant_budget(session, tenant_id=tenant_id)
    assert budget is not None and budget.spent_micros == 100


async def test_record_budget_cost_updates_tenant_and_run(
    db: SessionFactory,
) -> None:
    tenant_id = await _tenant(db)
    await _set_tenant_budget(db, tenant_id, limit_micros=None, limit_actions=None)
    run_id = await _create_run(db, tenant_id, key="run-cost", limit_micros=1000)

    assert await _try_reserve(db, tenant_id, run_id=run_id) is True
    async with db() as session:
        await record_budget_cost(
            session, tenant_id=tenant_id, run_id=run_id, cost_micros=40
        )
        await session.commit()

    async with db() as session:
        tenant_budget = await get_tenant_budget(session, tenant_id=tenant_id)
        run_budget = await get_run_budget(
            session, tenant_id=tenant_id, run_id=run_id
        )
    assert tenant_budget is not None and tenant_budget.spent_micros == 40
    assert run_budget is not None
    assert run_budget.spent_micros == 40
    assert run_budget.spent_actions == 1


async def test_record_budget_cost_ignores_zero_and_none(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    await _set_tenant_budget(db, tenant_id, limit_micros=None, limit_actions=None)

    async with db() as session:
        await record_budget_cost(
            session, tenant_id=tenant_id, run_id=None, cost_micros=0
        )
        await record_budget_cost(
            session, tenant_id=tenant_id, run_id=None, cost_micros=None
        )
        await session.commit()

    async with db() as session:
        budget = await get_tenant_budget(session, tenant_id=tenant_id)
    assert budget is not None and budget.spent_micros == 0


async def test_parallel_reservations_do_not_oversell(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    await _set_tenant_budget(db, tenant_id, limit_micros=None, limit_actions=5)

    results = await asyncio.gather(
        *[_try_reserve(db, tenant_id) for _ in range(20)]
    )

    assert sum(results) == 5
    async with db() as session:
        budget = await get_tenant_budget(session, tenant_id=tenant_id)
    assert budget is not None and budget.spent_actions == 5


async def test_budgets_are_tenant_scoped(db: SessionFactory) -> None:
    first = await _tenant(db, "first")
    second = await _tenant(db, "second")
    await _set_tenant_budget(db, first, limit_micros=None, limit_actions=1)
    run_id = await _create_run(db, first, key="first-run", limit_actions=1)

    assert await _try_reserve(db, first) is True
    assert await _try_reserve(db, first) is False  # first tenant is exhausted
    assert await _try_reserve(db, second) is True  # second tenant is unaffected

    async with db() as session:
        crossed = await get_run_budget(session, tenant_id=second, run_id=run_id)
    assert crossed is None


async def test_run_budget_is_part_of_plan_identity(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    steps = [{"tool": "echo", "args": {}}]

    first_id = await _create_run(db, tenant_id, steps, key="identity", limit_actions=1)

    async with db() as session:
        replay = await create_run(
            session,
            tenant_id=tenant_id,
            steps=steps,
            idempotency_key="identity",
            actor="agent",
            limit_actions=1,
        )
        await session.commit()
    assert replay.created is False
    assert replay.run.id == first_id

    with pytest.raises(RunIdempotencyConflict):
        async with db() as session:
            await create_run(
                session,
                tenant_id=tenant_id,
                steps=steps,
                idempotency_key="identity",
                actor="agent",
                limit_actions=2,
            )

    with pytest.raises(RunIdempotencyConflict):
        async with db() as session:
            await create_run(
                session,
                tenant_id=tenant_id,
                steps=steps,
                idempotency_key="identity",
                actor="agent",
            )


async def test_setting_a_budget_keeps_spent_counters(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    await _set_tenant_budget(db, tenant_id, limit_micros=None, limit_actions=5)

    assert await _try_reserve(db, tenant_id) is True
    assert await _try_reserve(db, tenant_id) is True

    await _set_tenant_budget(db, tenant_id, limit_micros=100, limit_actions=None)

    async with db() as session:
        budget = await get_tenant_budget(session, tenant_id=tenant_id)
    assert budget is not None
    assert budget.spent_actions == 2
    assert budget.limit_micros == 100
    assert budget.limit_actions is None


async def test_negative_limits_are_rejected(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    with pytest.raises(ValueError):
        async with db() as session:
            await set_tenant_budget(
                session, tenant_id=tenant_id, limit_micros=-1, limit_actions=None
            )


async def test_record_gateway_usage_reports_only_new_rows(
    db: SessionFactory,
) -> None:
    tenant_id = await _tenant(db)
    tool = tool_name()
    await _policy(db, tenant_id, tool, PolicyMode.AUTO_APPROVE)
    action_id = await _submit(db, tenant_id, tool, "usage-1")

    usage = ToolUsage(
        provider="test", model="m", input_tokens=1, output_tokens=1, cost_micros=5
    )
    async with db() as session:
        first = await record_gateway_usage(
            session,
            tenant_id=tenant_id,
            action_id=action_id,
            run_id=None,
            usage=usage,
        )
        await session.commit()
    async with db() as session:
        second = await record_gateway_usage(
            session,
            tenant_id=tenant_id,
            action_id=action_id,
            run_id=None,
            usage=usage,
        )
        await session.commit()

    assert first is True
    assert second is False


async def test_worker_blocks_a_run_when_the_run_budget_is_exhausted(
    db: SessionFactory,
) -> None:
    tenant_id = await _tenant(db)
    tool = tool_name("echo")
    calls: list[int] = []

    async def handler(args, context):
        calls.append(args["i"])
        return {"ok": True}

    register_tool(tool, handler)
    await _policy(db, tenant_id, tool, PolicyMode.AUTO_APPROVE)
    run_id = await _create_run(
        db,
        tenant_id,
        [{"tool": tool, "args": {"i": i}} for i in range(3)],
        key="run-budget",
        limit_actions=2,
    )

    assert await runner.run_once(db, worker_id="w1") is True

    async with db() as session:
        run = await session.get(Run, run_id)
        assert run is not None
        assert run.status == RunState.BLOCKED.value
        assert run.locked_by is None
        actions = list(
            (
                await session.scalars(
                    select(Action)
                    .where(Action.run_id == run_id)
                    .order_by(Action.step_index)
                )
            ).all()
        )
        run_states = list(
            (
                await session.scalars(
                    select(RunEvent.to_state)
                    .where(RunEvent.run_id == run_id)
                    .order_by(RunEvent.id)
                )
            ).all()
        )

    assert [action.state for action in actions] == [
        "succeeded",
        "succeeded",
        "blocked",
    ]
    assert calls == [0, 1]
    assert run_states[-1] == "blocked"


async def test_standalone_action_is_blocked_when_tenant_budget_is_exhausted(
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
    await _set_tenant_budget(db, tenant_id, limit_micros=None, limit_actions=0)
    action_id = await _submit(db, tenant_id, tool, "blocked-1")

    assert await runner.action_once(db, worker_id="w1") is False
    assert calls == []

    async with db() as session:
        action = await session.get(Action, action_id)
        to_states = list(
            (
                await session.scalars(
                    select(ActionEvent.to_state)
                    .where(ActionEvent.action_id == action_id)
                    .order_by(ActionEvent.id)
                )
            ).all()
        )
    assert action is not None and action.state == ActionState.BLOCKED.value
    assert to_states == ["pending", "approved", "blocked"]


async def test_get_budget_defaults_to_unlimited(
    client: AsyncClient, db: SessionFactory
) -> None:
    tenant_id = await _tenant(db)
    key = await _key(db, tenant_id, Role.VIEWER)

    response = await client.get("/v1/budget", headers=_auth(key))

    assert response.status_code == 200
    body = response.json()
    assert body == {
        "scope": SCOPE_TENANT,
        "limit_micros": None,
        "limit_actions": None,
        "spent_micros": 0,
        "spent_actions": 0,
        "remaining_micros": None,
        "remaining_actions": None,
    }


async def test_put_budget_requires_admin(
    client: AsyncClient, db: SessionFactory
) -> None:
    tenant_id = await _tenant(db)
    agent = await _key(db, tenant_id, Role.AGENT)

    response = await client.put(
        "/v1/budget", json={"limit_actions": 5}, headers=_auth(agent)
    )

    assert response.status_code == 403
    async with db() as session:
        assert await get_tenant_budget(session, tenant_id=tenant_id) is None


async def test_put_budget_sets_limits_and_is_idempotent(
    client: AsyncClient, db: SessionFactory
) -> None:
    tenant_id = await _tenant(db)
    admin = await _key(db, tenant_id, Role.ADMIN)

    first = await client.put(
        "/v1/budget",
        json={"limit_micros": 1000, "limit_actions": 5},
        headers=_auth(admin),
    )
    second = await client.put(
        "/v1/budget",
        json={"limit_micros": 1000, "limit_actions": 5},
        headers=_auth(admin),
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["limit_micros"] == 1000
    assert first.json()["limit_actions"] == 5
    assert first.json()["remaining_micros"] == 1000
    assert first.json()["remaining_actions"] == 5


async def test_put_budget_rejects_negative_limits(
    client: AsyncClient, db: SessionFactory
) -> None:
    tenant_id = await _tenant(db)
    admin = await _key(db, tenant_id, Role.ADMIN)

    response = await client.put(
        "/v1/budget", json={"limit_actions": -1}, headers=_auth(admin)
    )

    assert response.status_code == 422


async def test_budget_endpoints_are_tenant_scoped(
    client: AsyncClient, db: SessionFactory
) -> None:
    first = await _tenant(db, "first")
    second = await _tenant(db, "second")
    first_admin = await _key(db, first, Role.ADMIN)
    second_viewer = await _key(db, second, Role.VIEWER)

    await client.put(
        "/v1/budget", json={"limit_actions": 7}, headers=_auth(first_admin)
    )

    seen = await client.get("/v1/budget", headers=_auth(second_viewer))

    assert seen.status_code == 200
    assert seen.json()["limit_actions"] is None


async def test_submission_is_rate_limited_when_enabled(
    client: AsyncClient, db: SessionFactory, limited: None
) -> None:
    tenant_id = await _tenant(db)
    tool = tool_name()
    await _policy(db, tenant_id, tool, PolicyMode.AUTO_APPROVE)
    key = await _key(db, tenant_id, Role.AGENT)

    async def _submit_http(n: int) -> int:
        response = await client.post(
            "/v1/actions",
            json={"tool": tool, "args": {}},
            headers={**_auth(key), "Idempotency-Key": f"rl-{n}"},
        )
        return response.status_code

    statuses = [await _submit_http(n) for n in range(3)]

    assert statuses[:2] == [201, 201]
    assert statuses[2] == 429

    blocked = await client.post(
        "/v1/actions",
        json={"tool": tool, "args": {}},
        headers={**_auth(key), "Idempotency-Key": "rl-blocked"},
    )
    assert blocked.headers["Retry-After"] == "60"


async def test_rate_limit_is_per_tenant(
    client: AsyncClient, db: SessionFactory, limited: None
) -> None:
    first = await _tenant(db, "first")
    second = await _tenant(db, "second")
    tool = tool_name()
    await _policy(db, first, tool, PolicyMode.AUTO_APPROVE)
    await _policy(db, second, tool, PolicyMode.AUTO_APPROVE)
    first_key = await _key(db, first, Role.AGENT)
    second_key = await _key(db, second, Role.AGENT)

    async def _submit_http(k: str, n: int) -> int:
        response = await client.post(
            "/v1/actions",
            json={"tool": tool, "args": {}},
            headers={**_auth(k), "Idempotency-Key": f"{k}-{n}"},
        )
        return response.status_code

    # Exhaust the first tenant's window without touching the second.
    assert await _submit_http(first_key, 1) == 201
    assert await _submit_http(first_key, 2) == 201
    assert await _submit_http(first_key, 3) == 429
    assert await _submit_http(second_key, 1) == 201
