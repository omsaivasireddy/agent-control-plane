import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.roles import Role
from app.core.security import Principal, require_roles
from app.schemas import ApiKeyOut, CreateApiKeyRequest, CreatedApiKeyOut
from app.services.credentials import (
    ApiKeyNotFound,
    ApiKeyRevoked,
    create_api_key,
    list_api_keys,
    revoke_api_key,
    rotate_api_key,
)

router = APIRouter(prefix="/v1/admin", tags=["admin"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
Admin = Annotated[Principal, Depends(require_roles(Role.ADMIN))]


@router.post(
    "/api-keys", status_code=status.HTTP_201_CREATED, response_model=CreatedApiKeyOut
)
async def create_key(
    payload: CreateApiKeyRequest,
    session: SessionDep,
    principal: Admin,
) -> CreatedApiKeyOut:
    key, raw_key = await create_api_key(
        session,
        tenant_id=principal.tenant_id,
        name=payload.name,
        role=payload.role,
    )
    await session.commit()
    return CreatedApiKeyOut(
        id=key.id,
        name=key.name,
        role=key.role,
        created_at=key.created_at,
        revoked_at=key.revoked_at,
        api_key=raw_key,
    )


@router.get("/api-keys", response_model=list[ApiKeyOut])
async def list_keys(session: SessionDep, principal: Admin) -> list[ApiKeyOut]:
    keys = await list_api_keys(session, tenant_id=principal.tenant_id)
    return [ApiKeyOut.model_validate(key) for key in keys]


@router.post("/api-keys/{key_id}/revoke", response_model=ApiKeyOut)
async def revoke_key(
    key_id: uuid.UUID, session: SessionDep, principal: Admin
) -> ApiKeyOut:
    try:
        key = await revoke_api_key(
            session, tenant_id=principal.tenant_id, key_id=key_id
        )
    except ApiKeyNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    await session.commit()
    return ApiKeyOut.model_validate(key)


@router.post(
    "/api-keys/{key_id}/rotate",
    status_code=status.HTTP_201_CREATED,
    response_model=CreatedApiKeyOut,
)
async def rotate_key(
    key_id: uuid.UUID, session: SessionDep, principal: Admin
) -> CreatedApiKeyOut:
    try:
        key, raw_key = await rotate_api_key(
            session, tenant_id=principal.tenant_id, key_id=key_id
        )
    except ApiKeyNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    except ApiKeyRevoked as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    await session.commit()
    return CreatedApiKeyOut(
        id=key.id,
        name=key.name,
        role=key.role,
        created_at=key.created_at,
        revoked_at=key.revoked_at,
        api_key=raw_key,
    )
