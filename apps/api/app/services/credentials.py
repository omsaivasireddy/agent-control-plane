"""API-key lifecycle: create, list, revoke and rotate."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.roles import Role
from app.core.security import generate_api_key, hash_api_key
from app.models.api_key import ApiKey


class ApiKeyNotFound(Exception):
    """No key with this id exists for the given tenant."""


class ApiKeyRevoked(Exception):
    """The key was already revoked and cannot be rotated."""


def _validate_role(role: Role | str) -> str:
    try:
        return Role(role).value
    except ValueError as exc:
        raise ValueError(f"unknown role: {role!r}") from exc


async def create_api_key(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    name: str,
    role: Role | str,
) -> tuple[ApiKey, str]:
    raw_key = generate_api_key()
    key = ApiKey(
        tenant_id=tenant_id,
        name=name,
        key_hash=hash_api_key(raw_key),
        role=_validate_role(role),
    )
    session.add(key)
    await session.flush()
    return key, raw_key


async def list_api_keys(session: AsyncSession, *, tenant_id: uuid.UUID) -> list[ApiKey]:
    return list(
        (
            await session.scalars(
                select(ApiKey)
                .where(ApiKey.tenant_id == tenant_id)
                .order_by(ApiKey.created_at.desc())
            )
        ).all()
    )


async def revoke_api_key(
    session: AsyncSession, *, tenant_id: uuid.UUID, key_id: uuid.UUID
) -> ApiKey:
    key = (
        await session.execute(
            select(ApiKey)
            .where(ApiKey.id == key_id, ApiKey.tenant_id == tenant_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if key is None:
        raise ApiKeyNotFound(f"api key {key_id} not found for this tenant")
    if key.revoked_at is None:
        key.revoked_at = func.now()
        await session.flush()
        await session.refresh(key)
    return key


async def rotate_api_key(
    session: AsyncSession, *, tenant_id: uuid.UUID, key_id: uuid.UUID
) -> tuple[ApiKey, str]:
    key = (
        await session.execute(
            select(ApiKey)
            .where(ApiKey.id == key_id, ApiKey.tenant_id == tenant_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if key is None:
        raise ApiKeyNotFound(f"api key {key_id} not found for this tenant")
    if key.revoked_at is not None:
        raise ApiKeyRevoked("revoked keys cannot be rotated")

    raw_key = generate_api_key()
    replacement = ApiKey(
        tenant_id=tenant_id,
        name=key.name,
        key_hash=hash_api_key(raw_key),
        role=key.role,
    )
    session.add(replacement)
    key.revoked_at = func.now()
    await session.flush()
    await session.refresh(key)
    return replacement, raw_key
