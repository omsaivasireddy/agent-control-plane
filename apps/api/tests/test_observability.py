"""Tests for observability: Prometheus metrics and opt-in tracing.

Counters are process-global and cumulative, so every assertion reads the registry before and
after the action under test and compares the delta. Nothing here resets the registry: resetting
it would hide a missing ``registry=`` and let two metrics collide silently.

Tracing is asserted to stay inert by default. The opt-in switch exists so that a deployment
(and this suite) pays no exporter, no background thread and no network call unless asked.
"""

import uuid
from collections.abc import Mapping
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.core.metrics import REGISTRY, route_template
from app.core.policy import PolicyMode
from app.core.roles import Role
from app.core.security import generate_api_key, hash_api_key
from app.core.tooling import ToolUsage
from app.models.api_key import ApiKey
from app.models.policy import Policy
from app.models.tenant import Tenant
from app.services.budgets import BudgetExceeded, reserve_budget_action, set_tenant_budget
from app.services.submission import submit_governed_action
from app.services.usage import record_gateway_usage
from app.workers import runner
from app.workers.tools import register_tool

SessionFactory = async_sessionmaker[AsyncSession]

ARGS = {"to": "ops@example.com", "amount": 42}


def value(name: str, labels: Mapping[str, str]) -> float:
    """Read one sample from the registry, treating "no sample yet" as zero."""
    return REGISTRY.get_sample_value(name, dict(labels)) or 0.0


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


# --- The scrape endpoint and the HTTP middleware ---


async def test_metrics_endpoint_serves_prometheus_text(client: AsyncClient) -> None:
    await client.get("/health")

    response = await client.get("/metrics")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    # The exposition includes HELP/TYPE lines and the sample just recorded by the middleware.
    assert 'acp_http_requests_total{method="GET",path="/health",status="200"}' in response.text


async def test_requests_are_counted_and_timed_by_route_template(
    client: AsyncClient,
) -> None:
    count_labels = {"method": "GET", "path": "/health", "status": "200"}
    duration_labels = {"method": "GET", "path": "/health"}
    count_before = value("acp_http_requests_total", count_labels)
    duration_before = value("acp_http_request_duration_seconds_count", duration_labels)

    await client.get("/health")

    assert value("acp_http_requests_total", count_labels) == count_before + 1
    assert (
        value("acp_http_request_duration_seconds_count", duration_labels)
        == duration_before + 1
    )


async def test_path_parameters_do_not_explode_label_cardinality(
    client: AsyncClient,
) -> None:
    # Two different action ids must fold into one series whose label is the route template,
    # not the raw path. If the middleware labelled the raw path, this counter would stay at zero
    # and a new series would appear per id.
    labels = {"method": "GET", "path": "/v1/actions/{action_id}", "status": "401"}
    before = value("acp_http_requests_total", labels)

    await client.get(f"/v1/actions/{uuid.uuid4()}")
    await client.get(f"/v1/actions/{uuid.uuid4()}")

    assert value("acp_http_requests_total", labels) == before + 2


async def test_the_scrape_endpoint_is_not_counted(client: AsyncClient) -> None:
    labels = {"method": "GET", "path": "/metrics", "status": "200"}
    before = value("acp_http_requests_total", labels)

    await client.get("/metrics")

    assert value("acp_http_requests_total", labels) == before


async def test_metrics_can_be_disabled(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "metrics_enabled", False)

    response = await client.get("/metrics")

    assert response.status_code == 404


# --- Domain counters ---


async def test_submit_records_created_and_duplicate(
    client: AsyncClient, db: SessionFactory
) -> None:
    tenant_id = await _tenant(db)
    key = await _key(db, tenant_id, Role.AGENT)
    headers = {**_auth(key), "Idempotency-Key": "observed-1"}
    created_before = value("acp_actions_submitted_total", {"result": "created"})
    duplicate_before = value("acp_actions_submitted_total", {"result": "duplicate"})

    first = await client.post(
        "/v1/actions", json={"tool": "email.send", "args": ARGS}, headers=headers
    )
    second = await client.post(
        "/v1/actions", json={"tool": "email.send", "args": ARGS}, headers=headers
    )

    assert first.status_code == 201
    assert second.status_code == 200
    assert value("acp_actions_submitted_total", {"result": "created"}) == created_before + 1
    assert (
        value("acp_actions_submitted_total", {"result": "duplicate"})
        == duplicate_before + 1
    )


async def test_policy_decisions_are_counted(
    client: AsyncClient, db: SessionFactory
) -> None:
    tenant_id = await _tenant(db)
    key = await _key(db, tenant_id, Role.AGENT)
    await _policy(db, tenant_id, "email.send", PolicyMode.BLOCK)
    before = value("acp_policy_decisions_total", {"mode": "block"})

    response = await client.post(
        "/v1/actions",
        json={"tool": "email.send", "args": ARGS},
        headers={**_auth(key), "Idempotency-Key": "policy-metric"},
    )

    assert response.status_code == 201
    assert value("acp_policy_decisions_total", {"mode": "block"}) == before + 1


async def test_action_transitions_are_counted(
    client: AsyncClient, db: SessionFactory
) -> None:
    tenant_id = await _tenant(db)
    agent_key = await _key(db, tenant_id, Role.AGENT)
    approver_key = await _key(db, tenant_id, Role.APPROVER)
    submitted = await client.post(
        "/v1/actions",
        json={"tool": "email.send", "args": ARGS},
        headers={**_auth(agent_key), "Idempotency-Key": "transition-metric"},
    )
    action = submitted.json()
    before = value("acp_action_transitions_total", {"to_state": "approved"})

    approved = await client.post(
        f"/v1/actions/{action['id']}/approve",
        json={"args_digest": action["args_digest"]},
        headers=_auth(approver_key),
    )

    assert approved.status_code == 200
    assert value("acp_action_transitions_total", {"to_state": "approved"}) == before + 1


async def test_tool_execution_is_counted_and_timed(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    tool = f"tool.{uuid.uuid4().hex[:8]}"
    seen: list[Mapping[str, Any]] = []

    async def handler(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        seen.append(dict(args))
        return {"ok": True}

    register_tool(tool, handler)
    await _policy(db, tenant_id, tool, PolicyMode.AUTO_APPROVE)

    async with db() as session:
        await submit_governed_action(
            session,
            tenant_id=tenant_id,
            tool=tool,
            args={"value": 1},
            idempotency_key="tool-metric",
            actor="agent",
        )
        await session.commit()

    ok_before = value("acp_tool_executions_total", {"tool": tool, "outcome": "ok"})
    duration_before = value("acp_tool_duration_seconds_count", {"tool": tool})

    assert await runner.action_once(db, worker_id="w1") is True

    assert seen == [{"value": 1}]
    assert value("acp_tool_executions_total", {"tool": tool, "outcome": "ok"}) == ok_before + 1
    assert (
        value("acp_tool_duration_seconds_count", {"tool": tool}) == duration_before + 1
    )


async def test_budget_exhaustion_is_counted(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    async with db() as session:
        await set_tenant_budget(
            session, tenant_id=tenant_id, limit_micros=None, limit_actions=0
        )
        await session.commit()

    before = value("acp_budget_blocked_total", {"scope": "tenant"})

    async with db() as session:
        with pytest.raises(BudgetExceeded):
            await reserve_budget_action(session, tenant_id=tenant_id)

    assert value("acp_budget_blocked_total", {"scope": "tenant"}) == before + 1


async def test_gateway_usage_is_counted_once(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    async with db() as session:
        submitted = await submit_governed_action(
            session,
            tenant_id=tenant_id,
            tool="llm.complete",
            args={"prompt": "question"},
            idempotency_key="gateway-metric",
            actor="agent",
        )
        await session.commit()
        action_id = submitted.action.id

    usage = ToolUsage(
        provider="test",
        model="test-model",
        input_tokens=10,
        output_tokens=5,
        cost_micros=20,
    )
    call_labels = {"provider": "test", "model": "test-model", "cached": "false"}
    calls_before = value("acp_gateway_calls_total", call_labels)
    input_before = value(
        "acp_gateway_tokens_total", {"provider": "test", "direction": "input"}
    )
    cost_before = value("acp_gateway_cost_micros_total", {"provider": "test"})

    async with db() as session:
        inserted = await record_gateway_usage(
            session,
            tenant_id=tenant_id,
            action_id=action_id,
            run_id=None,
            usage=usage,
        )
        await session.commit()
        assert inserted is True

    # A late duplicate result must not be billed twice, so it must not be counted twice.
    async with db() as session:
        inserted = await record_gateway_usage(
            session,
            tenant_id=tenant_id,
            action_id=action_id,
            run_id=None,
            usage=usage,
        )
        await session.commit()
        assert inserted is False

    assert value("acp_gateway_calls_total", call_labels) == calls_before + 1
    assert (
        value("acp_gateway_tokens_total", {"provider": "test", "direction": "input"})
        == input_before + 10
    )
    assert value("acp_gateway_cost_micros_total", {"provider": "test"}) == cost_before + 20


# --- Route template helper ---


def test_route_template_uses_the_matched_route() -> None:
    class _Route:
        path = "/v1/things/{thing_id}"

    assert route_template({"route": _Route()}) == "/v1/things/{thing_id}"


def test_route_template_falls_back_when_no_route_matched() -> None:
    assert route_template({}) == "<unmatched>"
    assert route_template({"route": None}) == "<unmatched>"


# --- Tracing is opt-in ---


def test_tracing_is_off_by_default() -> None:
    from app.core.tracing import tracing_enabled

    assert settings.otel_enabled is False
    assert tracing_enabled() is False


def test_disabled_tracing_installs_no_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider

    from app.core import tracing

    monkeypatch.setattr(tracing.settings, "otel_enabled", False)

    tracing.init_tracing(None, None, "test-service")

    # The default provider is a proxy, not a real SDK provider with an exporter behind it.
    assert not isinstance(trace.get_tracer_provider(), TracerProvider)
