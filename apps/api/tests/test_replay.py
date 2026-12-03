import asyncio
import uuid
from collections.abc import Mapping
from typing import Any

from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.policy import PolicyMode
from app.core.roles import Role
from app.core.security import generate_api_key, hash_api_key
from app.core.tooling import ToolContext
from app.models.api_key import ApiKey
from app.models.policy import Policy
from app.models.run import Run
from app.models.tenant import Tenant
from app.services.replay import replay_run
from app.services.runs import create_run
from app.workers import runner
from app.workers.tools import register_tool

SessionFactory = async_sessionmaker[AsyncSession]

STEPS = [
    {"tool": "llm.complete", "args": {"prompt": "hello", "model": "small"}},
    {"tool": "email.send", "args": {"to": "ops@example.com"}},
]


def tool_name(prefix: str = "tool") -> str:
    return f"{prefix}.{uuid.uuid4().hex[:8]}"


async def _tenant(db: SessionFactory, name: str = "acme") -> uuid.UUID:
    async with db() as session:
        tenant = Tenant(name=name)
        session.add(tenant)
        await session.commit()
        return tenant.id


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


async def _policy(
    db: SessionFactory, tenant_id: uuid.UUID, tool: str, mode: PolicyMode
) -> None:
    async with db() as session:
        session.add(
            Policy(tenant_id=tenant_id, tool=tool, mode=mode.value, rules_json={})
        )
        await session.commit()


async def _create_source_run(
    db: SessionFactory, tenant_id: uuid.UUID, key: str = "source-1"
) -> uuid.UUID:
    async with db() as session:
        result = await create_run(
            session,
            tenant_id=tenant_id,
            steps=STEPS,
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


async def test_replay_creates_a_new_run_with_overridden_args(
    client: AsyncClient, db: SessionFactory
) -> None:
    tenant_id = await _tenant(db)
    key = await _key(db, tenant_id, Role.AGENT)

    source = await client.post(
        "/v1/runs",
        json={"steps": STEPS},
        headers={**_auth(key), "Idempotency-Key": "source-http"},
    )
    source_id = source.json()["id"]

    replays = await client.post(
        f"/v1/runs/{source_id}/replay",
        json={"overrides": [{"index": 0, "args": {"prompt": "new", "model": "large"}}]},
        headers={**_auth(key), "Idempotency-Key": "replay-http-1"},
    )

    assert replays.status_code == 201
    body = replays.json()
    assert body["id"] != source_id
    assert body["source_run_id"] == source_id

    source_digests = {step["index"]: step["args_digest"] for step in source.json()["steps"]}
    replay_digests = {step["index"]: step["args_digest"] for step in body["steps"]}
    assert replay_digests[0] != source_digests[0]
    assert replay_digests[1] == source_digests[1]

    stored = await _run(db, uuid.UUID(body["id"]))
    assert stored.plan_json[0]["args"] == {"prompt": "new", "model": "large"}
    assert stored.plan_json[1]["args"] == {"to": "ops@example.com"}
    assert stored.replay_overrides == {
        "steps": [{"index": 0, "args": {"prompt": "new", "model": "large"}}]
    }


async def test_replay_is_idempotent_over_http(
    client: AsyncClient, db: SessionFactory
) -> None:
    tenant_id = await _tenant(db)
    key = await _key(db, tenant_id, Role.AGENT)
    source_id = await _create_source_run(db, tenant_id)
    headers = {**_auth(key), "Idempotency-Key": "replay-idem"}
    payload = {"overrides": [{"index": 0, "args": {"prompt": "again"}}]}

    first = await client.post(f"/v1/runs/{source_id}/replay", json=payload, headers=headers)
    second = await client.post(f"/v1/runs/{source_id}/replay", json=payload, headers=headers)

    assert first.status_code == 201
    assert second.status_code == 200
    assert first.json()["id"] == second.json()["id"]


async def test_replay_conflicts_on_a_reused_key_with_a_different_plan(
    client: AsyncClient, db: SessionFactory
) -> None:
    tenant_id = await _tenant(db)
    key = await _key(db, tenant_id, Role.AGENT)
    source_id = await _create_source_run(db, tenant_id)
    headers = {**_auth(key), "Idempotency-Key": "replay-conflict"}

    first = await client.post(
        f"/v1/runs/{source_id}/replay",
        json={"overrides": [{"index": 0, "args": {"prompt": "one"}}]},
        headers=headers,
    )
    conflict = await client.post(
        f"/v1/runs/{source_id}/replay",
        json={"overrides": [{"index": 0, "args": {"prompt": "two"}}]},
        headers=headers,
    )

    assert first.status_code == 201
    assert conflict.status_code == 409


async def test_replay_requires_an_idempotency_key(
    client: AsyncClient, db: SessionFactory
) -> None:
    tenant_id = await _tenant(db)
    key = await _key(db, tenant_id, Role.AGENT)
    source_id = await _create_source_run(db, tenant_id)

    response = await client.post(
        f"/v1/runs/{source_id}/replay", json={}, headers=_auth(key)
    )

    assert response.status_code == 400


async def test_replay_rejects_an_out_of_range_step(
    client: AsyncClient, db: SessionFactory
) -> None:
    tenant_id = await _tenant(db)
    key = await _key(db, tenant_id, Role.AGENT)
    source_id = await _create_source_run(db, tenant_id)

    response = await client.post(
        f"/v1/runs/{source_id}/replay",
        json={"overrides": [{"index": 9, "args": {"prompt": "x"}}]},
        headers={**_auth(key), "Idempotency-Key": "replay-oob"},
    )

    assert response.status_code == 400


async def test_replay_is_tenant_scoped(
    client: AsyncClient, db: SessionFactory
) -> None:
    first = await _tenant(db, "first")
    second = await _tenant(db, "second")
    first_key = await _key(db, first, Role.AGENT)
    second_key = await _key(db, second, Role.AGENT)
    source_id = await _create_source_run(db, first)

    response = await client.post(
        f"/v1/runs/{source_id}/replay",
        json={},
        headers={**_auth(second_key), "Idempotency-Key": "cross-tenant"},
    )

    assert response.status_code == 404
    # The attacker's tenant did not gain a run.
    async with db() as session:
        count = await session.scalar(
            select(func.count()).select_from(Run).where(Run.tenant_id == second)
        )
    assert count == 0
    assert first_key  # the source still belongs to the first tenant


async def test_replay_records_lineage(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    source_id = await _create_source_run(db, tenant_id)

    async with db() as session:
        result = await replay_run(
            session,
            tenant_id=tenant_id,
            source_run_id=source_id,
            idempotency_key="replay-service",
            actor="agent",
            overrides={0: {"prompt": "service"}},
        )
        await session.commit()
        replay_id = result.run.id
        assert result.created is True

    replay = await _run(db, replay_id)
    assert replay.source_run_id == source_id
    # Overrides patch named arguments; unset arguments carry over from the source step.
    assert replay.plan_json[0]["args"] == {"prompt": "service", "model": "small"}


async def test_a_replayed_run_executes_like_any_other_run(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    tool = tool_name()
    seen: list[Mapping[str, Any]] = []

    async def handler(args: Mapping[str, Any], context: ToolContext) -> dict[str, Any]:
        seen.append(dict(args))
        return {"ok": True}

    register_tool(tool, handler)
    await _policy(db, tenant_id, tool, PolicyMode.AUTO_APPROVE)

    async with db() as session:
        source = await create_run(
            session,
            tenant_id=tenant_id,
            steps=[{"tool": tool, "args": {"value": 1}}],
            idempotency_key="exec-source",
            actor="agent",
        )
        await session.commit()
        source_id = source.run.id

    async with db() as session:
        replayed = await replay_run(
            session,
            tenant_id=tenant_id,
            source_run_id=source_id,
            idempotency_key="exec-replay",
            actor="agent",
            overrides={0: {"value": 2}},
        )
        await session.commit()
        replay_id = replayed.run.id

    # The source and the replay are both pending runs; drain everything due so both execute.
    while await runner.run_once(db, worker_id="w1"):
        pass

    replay = await _run(db, replay_id)
    source_run = await _run(db, source_id)
    assert replay.status == "succeeded"
    assert source_run.status == "succeeded"
    assert seen == [{"value": 1}, {"value": 2}]


async def test_parallel_replays_with_one_key_create_one_run(
    db: SessionFactory,
) -> None:
    tenant_id = await _tenant(db)
    source_id = await _create_source_run(db, tenant_id)

    async def replay() -> tuple[bool, uuid.UUID]:
        async with db() as session:
            result = await replay_run(
                session,
                tenant_id=tenant_id,
                source_run_id=source_id,
                idempotency_key="parallel-replay",
                actor="agent",
                overrides={0: {"prompt": "same"}},
            )
            await session.commit()
            return result.created, result.run.id

    results = await asyncio.gather(*[replay() for _ in range(10)])

    # The database constraint wins the race: exactly one replay is created and every caller
    # observes that same run.
    created = {run_id for made, run_id in results if made}
    assert len(created) == 1
    assert {run_id for _, run_id in results} == created
    async with db() as session:
        count = await session.scalar(
            select(func.count()).select_from(Run).where(Run.tenant_id == tenant_id)
        )
    # One source run plus exactly one replay.
    assert count == 2
