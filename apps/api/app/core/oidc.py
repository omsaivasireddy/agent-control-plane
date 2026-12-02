"""OIDC/JWT authentication.

Tokens are verified against a JWKS endpoint with signature, issuer, audience and expiry
checks. API keys never reach this module: they are recognised by their ``acp_`` prefix and
resolved against the database.
"""

import asyncio
import uuid
from typing import Any

import jwt
from jwt import PyJWKClient, PyJWKClientConnectionError

from app.core.config import settings
from app.core.principal import Principal
from app.core.roles import Role


class InvalidCredential(Exception):
    """The caller's credential is missing, malformed, expired or not recognised."""


class AuthenticationUnavailable(Exception):
    """The identity provider could not be reached; the credential is not at fault."""


_jwk_clients: dict[str, PyJWKClient] = {}


def get_jwk_client() -> PyJWKClient:
    url = settings.oidc_jwks_url
    if url is None:
        raise InvalidCredential("OIDC is not configured")
    client = _jwk_clients.get(url)
    if client is None:
        client = PyJWKClient(url, cache_keys=True, lifespan=300)
        _jwk_clients[url] = client
    return client


def get_signing_key(token: str) -> Any:
    """Resolve the verification key for a token. Blocking; call it in a thread."""
    return get_jwk_client().get_signing_key_from_jwt(token).key


async def authenticate_oidc(token: str) -> Principal:
    if not settings.oidc_enabled:
        raise InvalidCredential("OIDC is not configured")

    try:
        key = await asyncio.to_thread(get_signing_key, token)
        claims = jwt.decode(
            token,
            key,
            algorithms=settings.oidc_algorithm_list,
            audience=settings.oidc_audience,
            issuer=settings.oidc_issuer,
            leeway=settings.oidc_leeway_seconds,
            options={"require": ["exp", "iss", "aud", "sub"]},
        )
    except PyJWKClientConnectionError as exc:
        # The provider is down, not the token. Do not tell the caller to re-authenticate.
        raise AuthenticationUnavailable("JWKS endpoint is unreachable") from exc
    except (jwt.PyJWTError, InvalidCredential) as exc:
        raise InvalidCredential("invalid OIDC token") from exc

    subject = str(claims.get("sub") or "")
    tenant_claim = claims.get(settings.oidc_tenant_claim)
    role_claim = claims.get(settings.oidc_role_claim)
    if not subject or tenant_claim is None or role_claim is None:
        raise InvalidCredential("OIDC token is missing required claims")

    try:
        tenant_id = uuid.UUID(str(tenant_claim))
        role = Role(str(role_claim))
    except ValueError as exc:
        raise InvalidCredential("OIDC token has an invalid tenant or role") from exc

    return Principal(
        tenant_id=tenant_id,
        role=role,
        auth_method="oidc",
        label=f"oidc:{subject}"[:100],
        api_key_id=None,
    )
