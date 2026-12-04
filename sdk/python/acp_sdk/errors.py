"""Errors raised by the SDK.

Every failure carries the action it belongs to where one exists, so a caller can log or surface
the id without parsing a message. The control plane owns the decision; the SDK only reports it.
"""

from __future__ import annotations

from .models import Action


class GovernedToolError(Exception):
    """Base class for every SDK error."""


class ToolArgumentError(GovernedToolError):
    """A decorated call produced arguments that cannot be sent as JSON."""


class ClientTransportError(GovernedToolError):
    """The API could not be reached after the configured retries."""


class ApiError(GovernedToolError):
    """The API answered with a non-2xx status."""

    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(f"API returned {status_code}: {detail}")


class ActionError(GovernedToolError):
    """A settled action did not succeed."""

    def __init__(self, action: Action) -> None:
        self.action = action
        super().__init__(self._message(action))

    def _message(self, action: Action) -> str:
        return f"action {action.id} ({action.tool}) is {action.state}"


class ApprovalRequired(ActionError):
    """The action is waiting for a human decision; the SDK never waits for one."""

    def __init__(self, action: Action) -> None:
        super().__init__(action)

    def _message(self, action: Action) -> str:
        return (
            f"action {action.id} ({action.tool}) requires approval; "
            f"approve it with args_digest {action.args_digest}"
        )


class PolicyBlocked(ActionError):
    """Policy blocked the action before it could run."""

    def _message(self, action: Action) -> str:
        reason = action.policy_reason or action.error or "no reason recorded"
        return f"action {action.id} ({action.tool}) was blocked by policy: {reason}"


class ActionRejected(ActionError):
    """An approver rejected the action."""


class ActionFailed(ActionError):
    """The handler ran and failed."""

    def _message(self, action: Action) -> str:
        detail = action.error or "no error recorded"
        return f"action {action.id} ({action.tool}) failed: {detail}"


class ActionUnknown(ActionError):
    """The worker may have had a side effect; the action needs reconciliation."""

    def _message(self, action: Action) -> str:
        return (
            f"action {action.id} ({action.tool}) is unknown; it may have executed and "
            "will not be replayed automatically"
        )


class GovernedToolTimeout(GovernedToolError):
    """Polling stopped before the action reached a terminal state."""

    def __init__(self, action: Action, waited_seconds: float) -> None:
        self.action = action
        self.waited_seconds = waited_seconds
        super().__init__(
            f"action {action.id} ({action.tool}) was still {action.state} after "
            f"{waited_seconds:.1f}s"
        )
