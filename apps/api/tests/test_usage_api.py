import uuid
from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.digest import digest_args
from app.core.roles import Role
from app.core.security import generate_api_key, hash_api_key
from app.core.states import ActionState
from app.models.action import Action
from app.models.api_key import ApiKey
from app.models.gateway_call import GatewayCall
from app.models.tenant import Tenant

SessionFactory = async_sessionmaker[AsyncSession]


async def _tenant(db: SessionFactory, name: str) -> uuid.UUID:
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


async def _call(
    db: SessionFactory,
    tenant_id: uuid.UUID,
    *,
    key: str,
    cached: bool = False,
    input_tokens: int = 10,
    output_tokens: int = 5,
    cost_micros: int | None = 100,
    saved_cost_micros: int = 0,
    at: datetime | None = None,
) -> None:
    args = {"prompt": key}
    async with db() as session:
        action = Action(
            tenant_id=tenant_id,
            tool="llm.complete",
            args=args,
            args_digest=digest_args(args),
            idempotency_key=key,
            state=ActionState.SUCCEEDED.value,
        )
        session.add(action)
        await session.flush()
        values = {
            "tenant_id": tenant_id,
            "action_id": action.id,
            "provider": "test",
            "model": "test-model",
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cost_micros": cost_micros,
            "saved_cost_micros": saved_cost_micros,
            "cached": cached,
            "attempts": 0 if cached else 1,
            "latency_ms": 0 if cached else 12,
        }
        if at is not None:
            values["at"] = at
        session.add(GatewayCall(**values))
        await session.commit()


async def test_usage_summary_is_tenant_scoped(
    client: AsyncClient, db: SessionFactory
) -> None:
    first = await _tenant(db, "first")
    second = await _tenant(db, "second")
    first_viewer = await _key(db, first, Role.VIEWER)
    second_viewer = await _key(db, second, Role.VIEWER)

    await _call(db, first, key="first-1", cost_micros=100)
    await _call(
        db,
        first,
        key="first-2",
        cached=True,
        cost_micros=0,
        saved_cost_micros=100,
    )
    await _call(db, first, key="first-3", cost_micros=None)
    await _call(db, second, key="second-1", cost_micros=999)

    response = await client.get("/v1/usage", headers=_auth(first_viewer))
    assert response.status_code == 200
    body = response.json()
    assert body == {
        "calls": 3,
        "cached_calls": 1,
        "cache_hit_rate": 0.3333,
        "input_tokens": 30,
        "output_tokens": 15,
        "cost_micros": 100,
        "unpriced_calls": 1,
        "saved_cost_micros": 100,
    }

    other = await client.get("/v1/usage", headers=_auth(second_viewer))
    assert other.status_code == 200
    assert other.json()["calls"] == 1
    assert other.json()["cost_micros"] == 999


async def test_usage_summary_filters_by_time(
    client: AsyncClient, db: SessionFactory
) -> None:
    tenant_id = await _tenant(db, "acme")
    viewer = await _key(db, tenant_id, Role.VIEWER)
    now = datetime.now(UTC)

    await _call(db, tenant_id, key="old", at=now - timedelta(hours=2))
    await _call(db, tenant_id, key="new", at=now - timedelta(minutes=5))

    recent = await client.get(
        "/v1/usage",
        params={
            "since": (now - timedelta(hours=1)).isoformat(),
            "until": (now + timedelta(hours=1)).isoformat(),
        },
        headers=_auth(viewer),
    )
    assert recent.status_code == 200
    assert recent.json()["calls"] == 1

    future = await client.get(
        "/v1/usage",
        params={"since": (now + timedelta(hours=1)).isoformat()},
        headers=_auth(viewer),
    )
    assert future.status_code == 200
    assert future.json()["calls"] == 0

    invalid = await client.get(
        "/v1/usage",
        params={
            "since": (now + timedelta(hours=1)).isoformat(),
            "until": now.isoformat(),
        },
        headers=_auth(viewer),
    )
    assert invalid.status_code == 400

    naive = await client.get(
        "/v1/usage",
        params={"since": "2026-01-01T00:00:00"},
        headers=_auth(viewer),
    )
    assert naive.status_code == 400


async def test_usage_requires_authentication(client: AsyncClient) -> None:
    response = await client.get("/v1/usage")
    assert response.status_code == 401
