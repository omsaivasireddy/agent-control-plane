"""Tool handler registry used by the worker.

Handlers run with no database transaction open. They receive a ``ToolContext`` (tenant,
action and run identity) and return either a plain payload mapping or a ``ToolResult`` that
also carries token/cost usage for the worker to persist with the action outcome.

The full tool transport layer is a later module; ``echo`` and ``llm.complete`` are the
built-ins needed for the current demo and tests.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from app.core.config import settings
from app.core.metrics import TOOL_DURATION, TOOL_EXECUTIONS
from app.core.tooling import ToolContext, ToolResult
from app.gateway.handler import llm_complete

Handler = Callable[
    [Mapping[str, Any], ToolContext], Awaitable[ToolResult | Mapping[str, Any]]
]

_HANDLERS: dict[str, Handler] = {}


class ToolNotRegistered(Exception):
    """No handler exists for this tool name."""


class InvalidToolResult(Exception):
    """A handler must return a JSON object or a ToolResult."""


def register_tool(name: str, handler: Handler) -> None:
    _HANDLERS[name] = handler


def registered_tools() -> tuple[str, ...]:
    return tuple(sorted(_HANDLERS))


def clear_tools() -> None:
    """Test helper: drop every handler, including the built-ins."""
    _HANDLERS.clear()


async def invoke_tool(
    tool: str, args: Mapping[str, Any], *, context: ToolContext
) -> ToolResult:
    handler = _HANDLERS.get(tool)
    if handler is None:
        TOOL_EXECUTIONS.labels(tool, "unregistered").inc()
        raise ToolNotRegistered(f"no handler registered for tool {tool!r}")

    started = time.perf_counter()
    try:
        async with asyncio.timeout(settings.tool_timeout_seconds):
            raw = await handler(args, context)
    except Exception:
        TOOL_EXECUTIONS.labels(tool, "error").inc()
        raise
    finally:
        TOOL_DURATION.labels(tool).observe(time.perf_counter() - started)

    if isinstance(raw, ToolResult):
        result = raw
    elif isinstance(raw, Mapping):
        result = ToolResult(payload=dict(raw))
    else:
        TOOL_EXECUTIONS.labels(tool, "error").inc()
        raise InvalidToolResult(
            f"handler for {tool!r} returned {type(raw).__name__}, expected an object"
        )
    TOOL_EXECUTIONS.labels(tool, "ok").inc()
    return result


async def _echo(
    args: Mapping[str, Any], context: ToolContext
) -> dict[str, Any]:
    return {"echo": dict(args)}


register_tool("echo", _echo)
register_tool("llm.complete", llm_complete)
