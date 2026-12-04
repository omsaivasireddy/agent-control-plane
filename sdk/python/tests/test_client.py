import json

import httpx
import pytest

from acp_sdk import (
    ActionFailed,
    ActionRejected,
    ActionUnknown,
    ApiError,
    ApprovalRequired,
    ClientTransportError,
    GovernedClient,
    GovernedToolTimeout,
    PolicyBlocked,
)

DIGEST = "a" * 64
ACTION = {
    "id": "11111111-1111-1111-1111-111111111111",
    "run_id": None,
    "tool": "email.send",
    "args_digest": DIGEST,
    "state": "approved",
    "policy_mode": "auto_approve",
    "policy_reason": "matched policy",
    "error": None,
    "created_at": "2026-12-04T00:00:00Z",
    "updated_at": "2026-12-04T00:00:00Z",
    "args": {"to": "ops@example.com"},
    "result": None,
}


def make_client(handler, **kwargs) -> GovernedClient:
    defaults = {
        "retry_backoff": 0,
        "poll_interval": 0.001,
        "wait_seconds": 1.0,
    }
    defaults.update(kwargs)
    return GovernedClient(
        "http://test", "acp_secret", transport=httpx.MockTransport(handler), **defaults
    )


def action(**overrides):
    payload = dict(ACTION)
    payload.update(overrides)
    return payload


def test_submit_sends_bearer_key_and_idempotency_header():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(201, json=action())

    with make_client(handler) as client:
        result = client.submit_action(
            "email.send", {"to": "ops@example.com"}, idempotency_key="call-1"
        )

    assert result.id == ACTION["id"]
    assert result.state == "approved"
    assert len(requests) == 1
    sent = requests[0]
    assert sent.method == "POST"
    assert sent.url.path == "/v1/actions"
    assert sent.headers["authorization"] == "Bearer acp_secret"
    assert sent.headers["idempotency-key"] == "call-1"
    assert json.loads(sent.content) == {
        "tool": "email.send",
        "args": {"to": "ops@example.com"},
    }


def test_omitted_key_is_fresh_per_submit():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(201, json=action())

    with make_client(handler) as client:
        client.submit_action("echo", {"n": 1})
        client.submit_action("echo", {"n": 1})

    keys = [request.headers["idempotency-key"] for request in requests]
    assert len(keys) == 2
    assert keys[0] != keys[1]
    assert all(len(key) == 32 for key in keys)


def test_submit_can_target_a_run():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(201, json=action(run_id="run-1"))

    with make_client(handler) as client:
        client.submit_action("echo", run_id="run-1")

    assert json.loads(requests[0].content)["run_id"] == "run-1"


def test_execute_returns_result_when_action_is_already_succeeded():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        return httpx.Response(
            201, json=action(state="succeeded", result={"delivered": True})
        )

    with make_client(handler) as client:
        result = client.execute("email.send", {"to": "ops@example.com"})

    assert result == {"delivered": True}


def test_execute_polls_until_terminal_and_returns_result():
    seen = iter(["running", "succeeded"])
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "POST":
            return httpx.Response(201, json=action(state="approved"))
        return httpx.Response(200, json=action(state=next(seen), result={"n": 2}))

    with make_client(handler) as client:
        result = client.execute("echo", {"n": 2})

    assert result == {"n": 2}
    assert [request.method for request in requests] == ["POST", "GET", "GET"]
    assert requests[1].url.path == f"/v1/actions/{ACTION['id']}"


def test_pending_action_raises_approval_required_with_digest():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(201, json=action(state="pending"))

    with make_client(handler) as client, pytest.raises(ApprovalRequired) as raised:
        client.execute("email.send", {"to": "ops@example.com"})

    assert raised.value.action.id == ACTION["id"]
    assert DIGEST in str(raised.value)
    assert raised.value.action.args_digest == DIGEST


@pytest.mark.parametrize(
    ("state", "error_type"),
    [
        ("rejected", ActionRejected),
        ("failed", ActionFailed),
        ("unknown", ActionUnknown),
    ],
)
def test_settled_non_success_states_raise_typed_errors(state, error_type):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            201, json=action(state=state, error="handler exploded")
        )

    with make_client(handler) as client, pytest.raises(error_type) as raised:
        client.execute("email.send")

    assert raised.value.action.state == state


def test_blocked_action_reports_policy_reason():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            201,
            json=action(
                state="blocked",
                policy_mode="block",
                policy_reason="tool is forbidden for this tenant",
            ),
        )

    with make_client(handler) as client, pytest.raises(
        PolicyBlocked, match="tool is forbidden"
    ):
        client.execute("email.send")


def test_wait_times_out_with_last_observed_action():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(201, json=action(state="approved"))
        return httpx.Response(200, json=action(state="running"))

    with make_client(handler, wait_seconds=0.01) as client, pytest.raises(
        GovernedToolTimeout
    ) as raised:
        client.execute("echo")

    assert raised.value.action.state == "running"


def test_api_error_exposes_status_and_detail():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"detail": "idempotency key reused"})

    with make_client(handler) as client, pytest.raises(ApiError) as raised:
        client.submit_action("echo", idempotency_key="same")

    assert raised.value.status_code == 409
    assert raised.value.detail == "idempotency key reused"


def test_submit_retries_transport_error_with_the_same_idempotency_key():
    attempts: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(request)
        if len(attempts) == 1:
            raise httpx.ConnectError("connection reset", request=request)
        return httpx.Response(201, json=action(state="succeeded", result={"ok": True}))

    with make_client(handler, max_retries=1) as client:
        result = client.execute("email.send")

    assert result == {"ok": True}
    assert len(attempts) == 2
    assert attempts[0].headers["idempotency-key"] == attempts[1].headers["idempotency-key"]


def test_retries_are_bounded_and_raise_transport_error():
    attempts: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(request)
        raise httpx.ConnectError("connection reset", request=request)

    with make_client(handler, max_retries=1) as client, pytest.raises(ClientTransportError):
        client.submit_action("echo")

    assert len(attempts) == 2


def test_server_error_is_retried_then_reported():
    attempts: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(request)
        return httpx.Response(503, text="not ready")

    with make_client(handler, max_retries=1) as client, pytest.raises(
        ClientTransportError, match="503"
    ):
        client.submit_action("echo")

    assert len(attempts) == 2


@pytest.mark.parametrize(
    ("approve", "expected_path", "expected_state"),
    [
        (True, "/v1/actions/abc/approve", "approved"),
        (False, "/v1/actions/abc/reject", "rejected"),
    ],
)
def test_decide_posts_digest_and_note(approve, expected_path, expected_state):
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=action(state=expected_state))

    with make_client(handler) as client:
        result = client.decide(
            "abc", approve=approve, args_digest=DIGEST, note="reviewed"
        )

    assert result.state == expected_state
    assert requests[0].url.path == expected_path
    assert json.loads(requests[0].content) == {
        "args_digest": DIGEST,
        "note": "reviewed",
    }


def test_client_validates_its_configuration():
    with pytest.raises(ValueError, match="base_url"):
        GovernedClient("", "acp_secret")
    with pytest.raises(ValueError, match="api_key"):
        GovernedClient("http://test", "  ")
    with pytest.raises(ValueError, match="poll_interval"):
        GovernedClient("http://test", "acp_secret", poll_interval=0)
