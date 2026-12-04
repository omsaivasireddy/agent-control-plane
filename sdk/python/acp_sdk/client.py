"""A small synchronous client over the Agent Control Plane ``/v1`` API.

The client only submits and observes governed actions; it never executes a tool. A decorated
tool body is a schema, and the worker owns execution through a registered handler. See ADR 0011
for why an SDK call generates a fresh idempotency key and reuses it across its own retries.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Mapping
from typing import Any, Self
from urllib.parse import quote

import httpx

from .errors import (
    ActionFailed,
    ActionRejected,
    ActionUnknown,
    ApiError,
    ApprovalRequired,
    ClientTransportError,
    GovernedToolTimeout,
    PolicyBlocked,
)
from .models import Action

_DEFAULT_TIMEOUT = 30.0
_DEFAULT_POLL_INTERVAL = 0.5
_DEFAULT_WAIT_SECONDS = 120.0
_DEFAULT_RETRIES = 2
_DEFAULT_RETRY_BACKOFF = 0.2


class GovernedClient:
    """Submit governed actions and follow them to a terminal state.

    ``api_key`` is an ``acp_`` key (or an OIDC bearer token). The SDK never reads it from the
    environment or logs it; the caller decides where the credential comes from.
    """

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: float = _DEFAULT_TIMEOUT,
        poll_interval: float = _DEFAULT_POLL_INTERVAL,
        wait_seconds: float = _DEFAULT_WAIT_SECONDS,
        max_retries: int = _DEFAULT_RETRIES,
        retry_backoff: float = _DEFAULT_RETRY_BACKOFF,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not base_url.strip():
            raise ValueError("base_url is required")
        if not api_key.strip():
            raise ValueError("api_key is required")
        if poll_interval <= 0:
            raise ValueError("poll_interval must be positive")
        if wait_seconds < 0:
            raise ValueError("wait_seconds cannot be negative")
        if max_retries < 0:
            raise ValueError("max_retries cannot be negative")

        self._poll_interval = poll_interval
        self._wait_seconds = wait_seconds
        self._max_retries = max_retries
        self._retry_backoff = retry_backoff
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            timeout=timeout,
            transport=transport,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Accept": "application/json",
                "User-Agent": "acp-sdk/0.1.0",
            },
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def submit_action(
        self,
        tool: str,
        args: Mapping[str, Any] | None = None,
        *,
        idempotency_key: str | None = None,
        run_id: str | None = None,
    ) -> Action:
        """Submit one action without waiting for execution.

        A key is generated when ``idempotency_key`` is omitted. Pass your own key to make a
        caller-level retry collapse into the same action instead of creating a second one.
        """
        if not tool:
            raise ValueError("tool is required")
        key = idempotency_key or uuid.uuid4().hex
        payload: dict[str, Any] = {"tool": tool, "args": dict(args or {})}
        if run_id is not None:
            payload["run_id"] = str(run_id)
        data = self._request(
            "POST",
            "/v1/actions",
            json=payload,
            headers={"Idempotency-Key": key},
        )
        return Action.from_json(data)

    def get_action(self, action_id: str) -> Action:
        return Action.from_json(self._request("GET", _action_path(action_id)))

    def decide(
        self,
        action_id: str,
        *,
        approve: bool,
        args_digest: str,
        note: str | None = None,
    ) -> Action:
        """Approve or reject with the digest the approver reviewed.

        The server compares the digest to the stored one; a changed payload is a ``409``.
        """
        verb = "approve" if approve else "reject"
        payload: dict[str, Any] = {"args_digest": args_digest}
        if note is not None:
            payload["note"] = note
        data = self._request(
            "POST",
            f"{_action_path(action_id)}/{verb}",
            json=payload,
        )
        return Action.from_json(data)

    def wait(
        self,
        action_id: str,
        *,
        poll_interval: float | None = None,
        wait_seconds: float | None = None,
    ) -> Action:
        """Poll until the action is terminal (or raise ``GovernedToolTimeout``)."""
        interval = self._poll_interval if poll_interval is None else poll_interval
        timeout = self._wait_seconds if wait_seconds is None else wait_seconds
        if interval <= 0:
            raise ValueError("poll_interval must be positive")
        if timeout < 0:
            raise ValueError("wait_seconds cannot be negative")
        started = time.monotonic()
        action: Action | None = None
        while True:
            action = self.get_action(action_id)
            if action.terminal:
                return action
            elapsed = time.monotonic() - started
            if elapsed >= timeout:
                raise GovernedToolTimeout(action, elapsed)
            time.sleep(min(interval, max(timeout - elapsed, 0.0)))

    def execute(
        self,
        tool: str,
        args: Mapping[str, Any] | None = None,
        *,
        idempotency_key: str | None = None,
        run_id: str | None = None,
        poll_interval: float | None = None,
        wait_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Submit, settle and return the action's result.

        A ``pending`` action raises ``ApprovalRequired`` immediately instead of holding the
        caller hostage to a human. ``blocked``, ``rejected``, ``failed`` and ``unknown`` raise
        their typed errors; ``approved`` and ``running`` are polled until terminal.
        """
        action = self.submit_action(
            tool, args, idempotency_key=idempotency_key, run_id=run_id
        )
        if action.state == "pending":
            # A human decision is not a transient state; do not poll for one.
            raise ApprovalRequired(action)
        if not action.terminal:
            action = self.wait(
                action.id, poll_interval=poll_interval, wait_seconds=wait_seconds
            )
        return _result_or_raise(action)

    def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        """Send one request, retrying transport errors and 5xx with the same headers.

        A retried submit therefore carries the same ``Idempotency-Key``, so the ledger returns
        the action created by the first attempt instead of creating another one.
        """
        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = self._client.request(method, path, **kwargs)
            except httpx.TransportError as exc:
                last_error = exc
            else:
                if response.status_code >= 500:
                    last_error = ApiError(response.status_code, _detail(response))
                elif response.status_code >= 400:
                    raise ApiError(response.status_code, _detail(response))
                else:
                    try:
                        data = response.json()
                    except ValueError as exc:
                        raise ApiError(
                            response.status_code, "response was not valid JSON"
                        ) from exc
                    if not isinstance(data, dict):
                        raise ApiError(
                            response.status_code, "response was not a JSON object"
                        )
                    return data

            if attempt < self._max_retries:
                time.sleep(self._retry_backoff * (attempt + 1))

        raise ClientTransportError(
            f"{method} {path} failed after {self._max_retries + 1} attempt(s): {last_error}"
        ) from last_error


def _action_path(action_id: str) -> str:
    return f"/v1/actions/{quote(str(action_id), safe='')}"


def _detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return response.text[:500] or f"HTTP {response.status_code}"
    if isinstance(payload, dict) and "detail" in payload:
        return str(payload["detail"])
    return str(payload)[:500]


def _result_or_raise(action: Action) -> dict[str, Any]:
    if action.state == "pending":
        raise ApprovalRequired(action)
    if action.state == "blocked":
        raise PolicyBlocked(action)
    if action.state == "rejected":
        raise ActionRejected(action)
    if action.state == "failed":
        raise ActionFailed(action)
    if action.state == "unknown":
        raise ActionUnknown(action)
    if action.state == "succeeded":
        return dict(action.result or {})
    raise ApiError(200, f"unexpected action state {action.state!r}")
