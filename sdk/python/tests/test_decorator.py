import asyncio
import json
from typing import Any

import httpx
import pytest

from acp_sdk import GovernedClient, ToolArgumentError, governed_tool

DIGEST = "b" * 64
ACTION = {
    "id": "22222222-2222-2222-2222-222222222222",
    "run_id": None,
    "tool": "email.send",
    "args_digest": DIGEST,
    "state": "succeeded",
    "policy_mode": "auto_approve",
    "policy_reason": None,
    "error": None,
    "created_at": "2026-12-04T00:00:00Z",
    "updated_at": "2026-12-04T00:00:00Z",
    "args": {},
    "result": {"delivered": True},
}


def make_client(handler, **kwargs) -> GovernedClient:
    defaults = {"retry_backoff": 0, "poll_interval": 0.001, "wait_seconds": 0.5}
    defaults.update(kwargs)
    return GovernedClient(
        "http://test", "acp_secret", transport=httpx.MockTransport(handler), **defaults
    )


def test_decorated_function_bound_arguments_become_tool_args():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(201, json=ACTION)

    with make_client(handler) as client:

        @governed_tool(client, tool="email.send")
        def send_email(to: str, subject: str, body: str = "") -> Any:
            raise AssertionError("the decorated body must never run locally")

        result = send_email("ops@example.com", "Deploy finished")

    assert result == {"delivered": True}
    sent = json.loads(requests[0].content)
    assert sent["tool"] == "email.send"
    assert sent["args"] == {
        "to": "ops@example.com",
        "subject": "Deploy finished",
        "body": "",
    }


def test_tool_name_defaults_to_function_name():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(201, json={**ACTION, "tool": "lookup"})

    with make_client(handler) as client:

        @governed_tool(client)
        def lookup(item_id: int) -> Any: ...

        lookup(7)

    assert json.loads(requests[0].content) == {
        "tool": "lookup",
        "args": {"item_id": 7},
    }


def test_async_function_is_awaited_without_blocking_protocol():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(201, json=ACTION)

    with make_client(handler) as client:

        @governed_tool(client, tool="email.send")
        async def send_email(to: str) -> Any: ...

        result = asyncio.run(send_email("ops@example.com"))

    assert result == {"delivered": True}
    assert json.loads(requests[0].content)["args"] == {"to": "ops@example.com"}


def test_non_json_arguments_raise_before_any_request():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(201, json=ACTION)

    with make_client(handler) as client:

        @governed_tool(client, tool="bad")
        def bad(payload: Any) -> Any: ...

        with pytest.raises(ToolArgumentError, match="not JSON-serializable"):
            bad(object())

    assert requests == []


def test_decorating_a_method_is_rejected():
    with make_client(lambda request: httpx.Response(201, json=ACTION)) as client:

        class Service:
            @governed_tool(client, tool="bad")
            def run(self, value: int) -> Any: ...

        with pytest.raises(ToolArgumentError, match="free function"):
            Service().run(1)


def test_governed_tool_requires_a_client():
    with pytest.raises(TypeError, match="GovernedClient"):
        governed_tool("http://test")  # type: ignore[arg-type]
