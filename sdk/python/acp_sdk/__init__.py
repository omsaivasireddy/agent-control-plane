"""Python SDK for Agent Control Plane.

Submit tool calls through the governed ``/v1`` API instead of calling the tool directly::

    from acp_sdk import GovernedClient, governed_tool

    client = GovernedClient("http://localhost:8000", api_key)

    @governed_tool(client, tool="email.send")
    def send_email(to: str, subject: str, body: str = "") -> None: ...

    send_email("ops@example.com", "Deploy finished")

The decorated body is a stub: the control plane checks policy, records the action and lets a
worker handler execute it.
"""

from .client import GovernedClient
from .decorators import governed_tool
from .errors import (
    ActionError,
    ActionFailed,
    ActionRejected,
    ActionUnknown,
    ApiError,
    ApprovalRequired,
    ClientTransportError,
    GovernedToolError,
    GovernedToolTimeout,
    PolicyBlocked,
    ToolArgumentError,
)
from .models import Action

__all__ = [
    "Action",
    "ActionError",
    "ActionFailed",
    "ActionRejected",
    "ActionUnknown",
    "ApiError",
    "ApprovalRequired",
    "ClientTransportError",
    "GovernedClient",
    "GovernedToolError",
    "GovernedToolTimeout",
    "PolicyBlocked",
    "ToolArgumentError",
    "governed_tool",
]
