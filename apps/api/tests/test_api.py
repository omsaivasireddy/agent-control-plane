import uuid
from decimal import Decimal

from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.policy import PolicyMode
from app.core.roles import Role
from app.core.security import generate_api_key, hash_api_key
from app.models.action import Action
from app.models.api_key import ApiKey
from app.models.policy import Policy
from app.models.tenant import Tenant

SessionFactory = async_sessionmaker[AsyncSession]

ARGS = {"to": "ops@example.com", "amount": 42}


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
    db: SessionFactory,
    tenant_id: uuid.UUID,
    tool: str,
    mode: PolicyMode,
    max_amount: Decimal | None = None,
) -> None:
    async with db() as session:
        session.add(
            Policy(
                tenant_id=tenant_id,
                tool=tool,
                mode=mode.value,
                max_amount=max_amount,
                rules_json={},
            )
        )
        await session.commit()


def _auth(raw_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {raw_key}"}


async def test_missing_and_invalid_keys_are_rejected(client: AsyncClient) -> None:
    assert (await client.get("/v1/me")).status_code == 401
    response = await client.get("/v1/me", headers=_auth("acp_not-a-real-key"))
    assert response.status_code == 401


async def test_me_returns_the_principal(client: AsyncClient, db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    raw_key = await _key(db, tenant_id, Role.VIEWER)

    response = await client.get("/v1/me", headers=_auth(raw_key))

    assert response.status_code == 200
    body = response.json()
    assert body["tenant_id"] == str(tenant_id)
    assert body["role"] == "viewer"


async def test_submit_is_idempotent_over_http(
    client: AsyncClient, db: SessionFactory
) -> None:
    tenant_id = await _tenant(db)
    raw_key = await _key(db, tenant_id, Role.AGENT)
    headers = {**_auth(raw_key), "Idempotency-Key": "http-1"}

    first = await client.post(
        "/v1/actions", json={"tool": "email.send", "args": ARGS}, headers=headers
    )
    second = await client.post(
        "/v1/actions", json={"tool": "email.send", "args": ARGS}, headers=headers
    )

    assert first.status_code == 201
    assert second.status_code == 200
    assert first.json()["id"] == second.json()["id"]
    assert first.json()["state"] == "pending"
    assert first.json()["policy_mode"] == "require_approval"

    async with db() as session:
        assert await session.scalar(select(func.count()).select_from(Action)) == 1


async def test_missing_idempotency_key_is_a_client_error(
    client: AsyncClient, db: SessionFactory
) -> None:
    tenant_id = await _tenant(db)
    raw_key = await _key(db, tenant_id, Role.AGENT)

    response = await client.post(
        "/v1/actions",
        json={"tool": "email.send", "args": ARGS},
        headers=_auth(raw_key),
    )

    assert response.status_code == 400


async def test_blocked_policy_is_visible_on_the_action(
    client: AsyncClient, db: SessionFactory
) -> None:
    tenant_id = await _tenant(db)
    raw_key = await _key(db, tenant_id, Role.AGENT)
    await _policy(db, tenant_id, "email.send", PolicyMode.BLOCK)

    response = await client.post(
        "/v1/actions",
        json={"tool": "email.send", "args": ARGS},
        headers={**_auth(raw_key), "Idempotency-Key": "blocked-1"},
    )

    assert response.status_code == 201
    assert response.json()["state"] == "blocked"
    assert response.json()["policy_mode"] == "block"


async def test_approval_flow_and_digest_binding(
    client: AsyncClient, db: SessionFactory
) -> None:
    tenant_id = await _tenant(db)
    agent_key = await _key(db, tenant_id, Role.AGENT)
    approver_key = await _key(db, tenant_id, Role.APPROVER)

    submitted = await client.post(
        "/v1/actions",
        json={"tool": "email.send", "args": ARGS},
        headers={**_auth(agent_key), "Idempotency-Key": "approve-1"},
    )
    action = submitted.json()

    wrong = await client.post(
        f"/v1/actions/{action['id']}/approve",
        json={"args_digest": "0" * 64},
        headers=_auth(approver_key),
    )
    assert wrong.status_code == 409

    approved = await client.post(
        f"/v1/actions/{action['id']}/approve",
        json={"args_digest": action["args_digest"], "note": "ok"},
        headers=_auth(approver_key),
    )
    assert approved.status_code == 200
    assert approved.json()["state"] == "approved"

    again = await client.post(
        f"/v1/actions/{action['id']}/approve",
        json={"args_digest": action["args_digest"]},
        headers=_auth(approver_key),
    )
    assert again.status_code == 409

    forbidden = await client.post(
        f"/v1/actions/{action['id']}/approve",
        json={"args_digest": action["args_digest"]},
        headers=_auth(agent_key),
    )
    assert forbidden.status_code == 403


async def test_cross_tenant_reads_are_not_found(
    client: AsyncClient, db: SessionFactory
) -> None:
    first = await _tenant(db, "first")
    second = await _tenant(db, "second")
    agent_key = await _key(db, first, Role.AGENT)
    other_key = await _key(db, second, Role.VIEWER)

    submitted = await client.post(
        "/v1/actions",
        json={"tool": "email.send", "args": ARGS},
        headers={**_auth(agent_key), "Idempotency-Key": "tenant-1"},
    )
    action_id = submitted.json()["id"]

    response = await client.get(f"/v1/actions/{action_id}", headers=_auth(other_key))

    assert response.status_code == 404


async def test_list_paginates_with_a_cursor(
    client: AsyncClient, db: SessionFactory
) -> None:
    tenant_id = await _tenant(db)
    raw_key = await _key(db, tenant_id, Role.VIEWER)
    await _policy(db, tenant_id, "email.send", PolicyMode.AUTO_APPROVE)
    agent_key = await _key(db, tenant_id, Role.AGENT)

    for index in range(3):
        response = await client.post(
            "/v1/actions",
            json={"tool": "email.send", "args": {**ARGS, "index": index}},
            headers={**_auth(agent_key), "Idempotency-Key": f"page-{index}"},
        )
        assert response.status_code == 201

    first_page = await client.get(
        "/v1/actions?limit=2", headers=_auth(raw_key)
    )
    assert first_page.status_code == 200
    assert len(first_page.json()["items"]) == 2
    cursor = first_page.json()["next_cursor"]
    assert cursor is not None

    second_page = await client.get(
        f"/v1/actions?limit=2&cursor={cursor}", headers=_auth(raw_key)
    )
    assert len(second_page.json()["items"]) == 1
    assert second_page.json()["next_cursor"] is None

    approved_only = await client.get(
        "/v1/actions?state=approved", headers=_auth(raw_key)
    )
    assert len(approved_only.json()["items"]) == 3
