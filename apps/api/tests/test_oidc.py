import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from httpx import AsyncClient
from jwt import PyJWKClientConnectionError

from app.core import oidc
from app.core.config import settings

ISSUER = "https://issuer.test"
AUDIENCE = "agent-control-plane"
TENANT_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")


@pytest.fixture(scope="module")
def rsa_keys():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return private_key, private_key.public_key()


@pytest.fixture
def oidc_config(monkeypatch, rsa_keys):
    monkeypatch.setattr(settings, "oidc_issuer", ISSUER)
    monkeypatch.setattr(settings, "oidc_audience", AUDIENCE)
    monkeypatch.setattr(settings, "oidc_jwks_url", f"{ISSUER}/jwks")
    monkeypatch.setattr(oidc, "get_signing_key", lambda token: rsa_keys[1])
    return rsa_keys


def _token(private_key, *, drop: tuple[str, ...] = (), **overrides) -> str:
    now = datetime.now(UTC)
    claims = {
        "sub": "user-1",
        "tenant_id": str(TENANT_ID),
        "role": "approver",
        "iss": ISSUER,
        "aud": AUDIENCE,
        "iat": now,
        "exp": now + timedelta(minutes=5),
    }
    claims.update(overrides)
    for claim in drop:
        claims.pop(claim, None)
    return jwt.encode(claims, private_key, algorithm="RS256")


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_valid_oidc_token_resolves_a_principal(
    client: AsyncClient, oidc_config
) -> None:
    response = await client.get("/v1/me", headers=_auth(_token(oidc_config[0])))

    assert response.status_code == 200
    body = response.json()
    assert body["tenant_id"] == str(TENANT_ID)
    assert body["role"] == "approver"
    assert body["auth_method"] == "oidc"
    assert body["api_key_id"] is None


async def test_expired_token_is_rejected(client: AsyncClient, oidc_config) -> None:
    expired = datetime.now(UTC) - timedelta(minutes=1)
    token = _token(oidc_config[0], exp=expired)

    assert (await client.get("/v1/me", headers=_auth(token))).status_code == 401


async def test_wrong_audience_is_rejected(client: AsyncClient, oidc_config) -> None:
    token = _token(oidc_config[0], aud="someone-else")

    assert (await client.get("/v1/me", headers=_auth(token))).status_code == 401


async def test_wrong_issuer_is_rejected(client: AsyncClient, oidc_config) -> None:
    token = _token(oidc_config[0], iss="https://evil.test")

    assert (await client.get("/v1/me", headers=_auth(token))).status_code == 401


async def test_token_signed_by_another_key_is_rejected(
    client: AsyncClient, oidc_config
) -> None:
    other_private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = _token(other_private)

    assert (await client.get("/v1/me", headers=_auth(token))).status_code == 401


@pytest.mark.parametrize("claim", ["role", "tenant_id", "sub"])
async def test_missing_claims_are_rejected(
    client: AsyncClient, oidc_config, claim: str
) -> None:
    token = _token(oidc_config[0], drop=(claim,))

    assert (await client.get("/v1/me", headers=_auth(token))).status_code == 401


async def test_invalid_role_and_tenant_are_rejected(
    client: AsyncClient, oidc_config
) -> None:
    bad_role = _token(oidc_config[0], role="superuser")
    bad_tenant = _token(oidc_config[0], tenant_id="not-a-uuid")

    assert (await client.get("/v1/me", headers=_auth(bad_role))).status_code == 401
    assert (await client.get("/v1/me", headers=_auth(bad_tenant))).status_code == 401


async def test_oidc_disabled_rejects_jwt(client: AsyncClient, monkeypatch) -> None:
    monkeypatch.setattr(settings, "oidc_issuer", None)
    monkeypatch.setattr(settings, "oidc_audience", None)
    monkeypatch.setattr(settings, "oidc_jwks_url", None)
    token = jwt.encode(
        {"sub": "user-1", "iss": ISSUER, "aud": AUDIENCE}, "x" * 32, algorithm="HS256"
    )

    assert (await client.get("/v1/me", headers=_auth(token))).status_code == 401


async def test_oidc_role_is_enforced(client: AsyncClient, oidc_config) -> None:
    agent_token = _token(oidc_config[0], role="agent")

    response = await client.post(
        "/v1/admin/api-keys",
        json={"name": "nope", "role": "viewer"},
        headers=_auth(agent_token),
    )

    assert response.status_code == 403


async def test_jwks_outage_is_not_reported_as_a_bad_token(
    client: AsyncClient, oidc_config, monkeypatch
) -> None:
    def unreachable(token: str):
        raise PyJWKClientConnectionError("connection refused")

    monkeypatch.setattr(oidc, "get_signing_key", unreachable)

    response = await client.get("/v1/me", headers=_auth(_token(oidc_config[0])))

    assert response.status_code == 503
    assert response.headers["retry-after"] == "5"
