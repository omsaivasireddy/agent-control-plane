import uuid

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.roles import Role
from app.core.security import generate_api_key, hash_api_key
from app.models.api_key import ApiKey
from app.models.tenant import Tenant

SessionFactory = async_sessionmaker[AsyncSession]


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


async def test_admin_creates_a_key_that_works_once(
    client: AsyncClient, db: SessionFactory
) -> None:
    tenant_id = await _tenant(db)
    admin_key = await _key(db, tenant_id, Role.ADMIN)

    created = await client.post(
        "/v1/admin/api-keys",
        json={"name": "ci-agent", "role": "agent"},
        headers=_auth(admin_key),
    )

    assert created.status_code == 201
    body = created.json()
    assert body["api_key"].startswith("acp_")
    assert body["role"] == "agent"
    assert "key_hash" not in body

    # The raw key is usable immediately; only its hash is persisted.
    me = await client.get("/v1/me", headers=_auth(body["api_key"]))
    assert me.status_code == 200
    assert me.json()["role"] == "agent"
    assert me.json()["api_key_id"] == body["id"]

    async with db() as session:
        stored = (await session.scalars(select(ApiKey))).all()
        assert body["api_key"] not in {key.key_hash for key in stored}
        assert hash_api_key(body["api_key"]) in {key.key_hash for key in stored}


async def test_only_admin_manages_keys(client: AsyncClient, db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    approver_key = await _key(db, tenant_id, Role.APPROVER)

    response = await client.post(
        "/v1/admin/api-keys",
        json={"name": "nope", "role": "agent"},
        headers=_auth(approver_key),
    )

    assert response.status_code == 403


async def test_list_keys_is_tenant_scoped(
    client: AsyncClient, db: SessionFactory
) -> None:
    first = await _tenant(db, "first")
    second = await _tenant(db, "second")
    admin_key = await _key(db, first, Role.ADMIN)
    await _key(db, second, Role.ADMIN)

    response = await client.get("/v1/admin/api-keys", headers=_auth(admin_key))

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert body[0]["name"] == "admin-key"


async def test_revoked_keys_stop_working(client: AsyncClient, db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    admin_key = await _key(db, tenant_id, Role.ADMIN)

    created = await client.post(
        "/v1/admin/api-keys",
        json={"name": "short-lived", "role": "viewer"},
        headers=_auth(admin_key),
    )
    key_id = created.json()["id"]
    raw_key = created.json()["api_key"]
    assert (await client.get("/v1/me", headers=_auth(raw_key))).status_code == 200

    revoked = await client.post(
        f"/v1/admin/api-keys/{key_id}/revoke", headers=_auth(admin_key)
    )
    assert revoked.status_code == 200
    assert revoked.json()["revoked_at"] is not None
    assert (await client.get("/v1/me", headers=_auth(raw_key))).status_code == 401

    # Revoking twice is idempotent, not an error.
    again = await client.post(
        f"/v1/admin/api-keys/{key_id}/revoke", headers=_auth(admin_key)
    )
    assert again.status_code == 200
    assert again.json()["revoked_at"] == revoked.json()["revoked_at"]


async def test_rotation_replaces_the_credential(
    client: AsyncClient, db: SessionFactory
) -> None:
    tenant_id = await _tenant(db)
    admin_key = await _key(db, tenant_id, Role.ADMIN)

    created = await client.post(
        "/v1/admin/api-keys",
        json={"name": "rotating", "role": "approver"},
        headers=_auth(admin_key),
    )
    key_id = created.json()["id"]
    old_raw = created.json()["api_key"]

    rotated = await client.post(
        f"/v1/admin/api-keys/{key_id}/rotate", headers=_auth(admin_key)
    )

    assert rotated.status_code == 201
    new_raw = rotated.json()["api_key"]
    assert new_raw != old_raw
    assert rotated.json()["name"] == "rotating"
    assert rotated.json()["role"] == "approver"

    assert (await client.get("/v1/me", headers=_auth(old_raw))).status_code == 401
    assert (await client.get("/v1/me", headers=_auth(new_raw))).status_code == 200

    blocked = await client.post(
        f"/v1/admin/api-keys/{key_id}/rotate", headers=_auth(admin_key)
    )
    assert blocked.status_code == 409


async def test_unknown_key_is_not_found(client: AsyncClient, db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    admin_key = await _key(db, tenant_id, Role.ADMIN)

    response = await client.post(
        f"/v1/admin/api-keys/{uuid.uuid4()}/revoke", headers=_auth(admin_key)
    )

    assert response.status_code == 404


async def test_key_management_cannot_cross_tenants(
    client: AsyncClient, db: SessionFactory
) -> None:
    first = await _tenant(db, "first")
    second = await _tenant(db, "second")
    first_admin = await _key(db, first, Role.ADMIN)
    second_admin = await _key(db, second, Role.ADMIN)

    created = await client.post(
        "/v1/admin/api-keys",
        json={"name": "second-only", "role": "agent"},
        headers=_auth(second_admin),
    )
    other_key_id = created.json()["id"]

    revoked = await client.post(
        f"/v1/admin/api-keys/{other_key_id}/revoke", headers=_auth(first_admin)
    )
    rotated = await client.post(
        f"/v1/admin/api-keys/{other_key_id}/rotate", headers=_auth(first_admin)
    )

    assert revoked.status_code == 404
    assert rotated.status_code == 404
    assert (await client.get("/v1/me", headers=_auth(created.json()["api_key"]))).status_code == 200
