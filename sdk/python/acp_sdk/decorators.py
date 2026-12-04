"""``@governed_tool`` turns a typed Python function into a governed action call.

The function body is never executed in the caller's process. It is a signature that names the
tool's arguments, so the same function is the schema an editor and a type checker see and the
payload the control plane submits to policy. Execution belongs to a worker handler.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import json
from collections.abc import Callable
from typing import Any, ParamSpec, TypeVar

from .client import GovernedClient
from .errors import ToolArgumentError

P = ParamSpec("P")
R = TypeVar("R")


def governed_tool(
    client: GovernedClient, *, tool: str | None = None
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Decorate a function as a governed tool.

    Usage::

        @governed_tool(client, tool="email.send")
        def send_email(to: str, subject: str, body: str = "") -> dict[str, Any]:
            '''Describe the tool. This body is a stub and is not executed.'''

    Every call submits a new action, polls it to a terminal state and returns its result. A
    fresh ``Idempotency-Key`` is generated per call; internal transport retries reuse it. To
    deduplicate across your own retries, call ``client.execute(..., idempotency_key=...)``
    directly (ADR 0011).
    """
    if not isinstance(client, GovernedClient):
        raise TypeError("governed_tool expects a GovernedClient")

    def decorate(function: Callable[P, R]) -> Callable[P, R]:
        name = tool or function.__name__
        if not name:
            raise ValueError("tool name cannot be empty")
        signature = inspect.signature(function)

        def build_arguments(args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any]:
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()
            arguments = dict(bound.arguments)
            if arguments:
                first = next(iter(signature.parameters.values())).name
                if first in {"self", "cls"}:
                    raise ToolArgumentError(
                        "decorate a free function, not a method: an instance cannot be "
                        "serialized into tool arguments"
                    )
            try:
                json.dumps(arguments)
            except (TypeError, ValueError) as exc:
                raise ToolArgumentError(
                    f"arguments for tool {name!r} are not JSON-serializable: {exc}"
                ) from exc
            return arguments

        if inspect.iscoroutinefunction(function):

            @functools.wraps(function)
            async def async_wrapper(*args: P.args, **kwargs: P.kwargs) -> Any:
                # The client is synchronous; run it off the event loop so polling does not
                # block other coroutines in the calling agent.
                return await asyncio.to_thread(
                    client.execute, name, build_arguments(args, kwargs)
                )

            return async_wrapper  # type: ignore[return-value]

        @functools.wraps(function)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> Any:
            return client.execute(name, build_arguments(args, kwargs))

        return wrapper  # type: ignore[return-value]

    return decorate
