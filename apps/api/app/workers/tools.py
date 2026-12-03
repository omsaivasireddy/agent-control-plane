"""Tool handler registry used by the run worker.

The full gateway (routing, retries, cache, cost) is module 5. Module 4 needs a real seam to
execute something, so handlers register here by name and the worker calls them under a
timeout with no database transaction open.
"""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from app.core.config import settings

Handler = Callable[[Mapping[str, Any]], Awaitable[dict[str, Any]]]

_HANDLERS: dict[str, Handler] = {}


class ToolNotRegistered(Exception):
    """No handler exists for this tool name."""


class InvalidToolResult(Exception):
    """A handler must return a JSON object."""


def register_tool(name: str, handler: Handler) -> None:
    _HANDLERS[name] = handler


def registered_tools() -> tuple[str, ...]:
    return tuple(sorted(_HANDLERS))


def clear_tools() -> None:
    """Test helper: drop every handler, including the built-ins."""
    _HANDLERS.clear()


async def invoke_tool(tool: str, args: Mapping[str, Any]) -> dict[str, Any]:
    handler = _HANDLERS.get(tool)
    if handler is None:
        raise ToolNotRegistered(f"no handler registered for tool {tool!r}")

    async with asyncio.timeout(settings.tool_timeout_seconds):
        result = await handler(args)

    if not isinstance(result, dict):
        raise InvalidToolResult(
            f"handler for {tool!r} returned {type(result).__name__}, expected an object"
        )
    return result


async def _echo(args: Mapping[str, Any]) -> dict[str, Any]:
    return {"echo": dict(args)}


register_tool("echo", _echo)
