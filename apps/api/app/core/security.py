"""API-key authentication and role checks.

Keys are random 256-bit tokens, so a SHA-256 lookup is sufficient; there is no password
guessing surface to slow down. The raw key is shown once at creation and only the hash is
stored.

A bearer token starting with ``acp_`` is an API key. Anything else is treated as an OIDC/JWT
token and verified in ``app.core.oidc``. API keys can never be mistaken for JWTs because JWTs
start with a base64 header, not this prefix.
"""

import hashlib
import secrets
from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.oidc import (
    AuthenticationUnavailable,
    InvalidCredential,
    authenticate_oidc,
)
from app.core.principal import Principal
from app.core.roles import Role
from app.models.api_key import ApiKey

API_KEY_PREFIX = "acp_"


def generate_api_key() -> str:
    return API_KEY_PREFIX + secrets.token_urlsafe(32)


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


async def get_principal(
    session: Annotated[AsyncSession, Depends(get_session)],
    authorization: Annotated[str | None, Header()] = None,
) -> Principal:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise _unauthorized("missing bearer token")

    token = authorization[7:].strip()
    if not token:
        raise _unauthorized("missing bearer token")

    if token.startswith(API_KEY_PREFIX):
        key = (
            await session.execute(
                select(ApiKey).where(
                    ApiKey.key_hash == hash_api_key(token),
                    ApiKey.revoked_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if key is None:
            raise _unauthorized("invalid or revoked API key")
        return Principal(
            tenant_id=key.tenant_id,
            role=Role(key.role),
            auth_method="api_key",
            label=f"api_key:{key.id}",
            api_key_id=key.id,
        )

    try:
        return await authenticate_oidc(token)
    except AuthenticationUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="identity provider unavailable",
            headers={"Retry-After": "5"},
        ) from exc
    except InvalidCredential as exc:
        raise _unauthorized("invalid OIDC token") from exc


def require_roles(*allowed: Role) -> Callable[..., Awaitable[Principal]]:
    async def dependency(
        principal: Annotated[Principal, Depends(get_principal)],
    ) -> Principal:
        if principal.role not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"role {principal.role.value} is not allowed here",
            )
        return principal

    return dependency


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )
