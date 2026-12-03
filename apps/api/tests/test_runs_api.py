import uuid

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.policy import PolicyMode
from app.core.roles import Role
from app.core.security import generate_api_key, hash_api_key
from app.models.action import Action
from app.models.api_key import ApiKey
from app.models.policy import Policy
from app.models.run import Run
from app.models.tenant import Tenant
from app.workers.runner import run_once
from app.workers.tools import register_tool

SessionFactory = async_sessionmaker[AsyncSession]

STEPS = [
    {"tool": "email.send", "args": {"to": "ops@example.com"}},
    {"tool": "email.send", "args": {"to": "dev@example.com"}},
]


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


async def _policy(
    db: SessionFactory, tenant_id: uuid.UUID, tool: str, mode: PolicyMode
) -> None:
    async with db() as session:
        session.add(
            Policy(tenant_id=tenant_id, tool=tool, mode=mode.value, rules_json={})
        )
        await session.commit()


def _auth(raw_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {raw_key}"}


async def test_create_run_requires_idempotency_key(
    client: AsyncClient, db: SessionFactory
) -> None:
    tenant_id = await _tenant(db)
    key = await _key(db, tenant_id, Role.AGENT)

    missing = await client.post(
        "/v1/runs", json={"steps": STEPS}, headers=_auth(key)
    )
    empty = await client.post(
        "/v1/runs",
        json={"steps": []},
        headers={**_auth(key), "Idempotency-Key": "empty"},
    )

    assert missing.status_code == 400
    assert empty.status_code == 422


async def test_create_run_is_idempotent_over_http(
    client: AsyncClient, db: SessionFactory
) -> None:
    tenant_id = await _tenant(db)
    key = await _key(db, tenant_id, Role.AGENT)
    headers = {**_auth(key), "Idempotency-Key": "run-http-1"}

    first = await client.post("/v1/runs", json={"steps": STEPS}, headers=headers)
    second = await client.post("/v1/runs", json={"steps": STEPS}, headers=headers)

    assert first.status_code == 201
    assert second.status_code == 200
    assert first.json()["id"] == second.json()["id"]
    body = first.json()
    assert body["status"] == "pending"
    assert body["next_step"] == 0
    assert body["total_steps"] == 2
    assert [step["index"] for step in body["steps"]] == [0, 1]
    assert all(step["state"] is None for step in body["steps"])
    assert "args" not in body["steps"][0]

    conflict = await client.post(
        "/v1/runs",
        json={"steps": [{"tool": "wire.transfer", "args": {}}]},
        headers=headers,
    )
    assert conflict.status_code == 409


async def test_roles_and_tenant_scope_on_runs(
    client: AsyncClient, db: SessionFactory
) -> None:
    first = await _tenant(db, "first")
    second = await _tenant(db, "second")
    agent = await _key(db, first, Role.AGENT)
    viewer = await _key(db, first, Role.VIEWER)
    approver = await _key(db, first, Role.APPROVER)
    other = await _key(db, second, Role.VIEWER)

    created = await client.post(
        "/v1/runs",
        json={"steps": STEPS},
        headers={**_auth(agent), "Idempotency-Key": "roles-1"},
    )
    run_id = created.json()["id"]

    assert (await client.get(f"/v1/runs/{run_id}", headers=_auth(viewer))).status_code == 200
    assert (
        await client.get(f"/v1/runs/{run_id}", headers=_auth(other))
    ).status_code == 404
    forbidden = await client.post(
        "/v1/runs",
        json={"steps": STEPS},
        headers={**_auth(approver), "Idempotency-Key": "roles-2"},
    )
    assert forbidden.status_code == 403


async def test_cancel_pending_run_then_conflict(
    client: AsyncClient, db: SessionFactory
) -> None:
    tenant_id = await _tenant(db)
    key = await _key(db, tenant_id, Role.AGENT)
    created = await client.post(
        "/v1/runs",
        json={"steps": STEPS},
        headers={**_auth(key), "Idempotency-Key": "cancel-1"},
    )
    run_id = created.json()["id"]

    canceled = await client.post(f"/v1/runs/{run_id}/cancel", headers=_auth(key))
    assert canceled.status_code == 200
    assert canceled.json()["status"] == "canceled"

    again = await client.post(f"/v1/runs/{run_id}/cancel", headers=_auth(key))
    assert again.status_code == 409

    # A canceled run is never claimed.
    assert await run_once(db, worker_id="w1") is False


async def test_run_list_paginates_with_a_cursor(
    client: AsyncClient, db: SessionFactory
) -> None:
    tenant_id = await _tenant(db)
    key = await _key(db, tenant_id, Role.VIEWER)
    agent = await _key(db, tenant_id, Role.AGENT)

    for index in range(3):
        response = await client.post(
            "/v1/runs",
            json={"steps": [{"tool": "email.send", "args": {"index": index}}]},
            headers={**_auth(agent), "Idempotency-Key": f"page-{index}"},
        )
        assert response.status_code == 201

    first_page = await client.get("/v1/runs?limit=2", headers=_auth(key))
    assert first_page.status_code == 200
    assert len(first_page.json()["items"]) == 2
    cursor = first_page.json()["next_cursor"]
    assert cursor is not None

    second_page = await client.get(
        f"/v1/runs?limit=2&cursor={cursor}", headers=_auth(key)
    )
    assert len(second_page.json()["items"]) == 1
    assert second_page.json()["next_cursor"] is None


async def test_api_approval_unblocks_the_worker(
    client: AsyncClient, db: SessionFactory
) -> None:
    tenant_id = await _tenant(db)
    tool = f"run.api.{uuid.uuid4().hex[:8]}"

    async def handler(args, context):
        return {"ok": True}

    register_tool(tool, handler)

    agent = await _key(db, tenant_id, Role.AGENT)
    approver = await _key(db, tenant_id, Role.APPROVER)

    created = await client.post(
        "/v1/runs",
        json={"steps": [{"tool": tool, "args": {"to": "ops@example.com"}}]},
        headers={**_auth(agent), "Idempotency-Key": "approve-run-1"},
    )
    run_id = created.json()["id"]

    assert await run_once(db, worker_id="w1") is True
    waiting = await client.get(f"/v1/runs/{run_id}", headers=_auth(agent))
    assert waiting.json()["status"] == "waiting_approval"
    digest = waiting.json()["steps"][0]["args_digest"]

    approved = await client.post(
        f"/v1/actions/{waiting.json()['steps'][0]['action_id']}/approve",
        json={"args_digest": digest},
        headers=_auth(approver),
    )
    assert approved.status_code == 200

    assert await run_once(db, worker_id="w2") is True

    done = await client.get(f"/v1/runs/{run_id}", headers=_auth(agent))
    assert done.json()["status"] == "succeeded"
    assert done.json()["steps"][0]["state"] == "succeeded"

    async with db() as session:
        run = await session.get(Run, uuid.UUID(run_id))
        assert run is not None and run.next_step == 1
        action = (
            await session.scalars(select(Action).where(Action.run_id == run.id))
        ).one()
        assert action.state == "succeeded"
