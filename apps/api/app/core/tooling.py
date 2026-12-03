"""Shared types for tool handlers.

Handlers run outside a database transaction. They receive a ``ToolContext`` with the
tenant/action/run identity, and return a ``ToolResult`` so the worker can persist usage in the
same transaction as the action outcome.
"""

import uuid
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class ToolContext:
    tenant_id: uuid.UUID
    action_id: uuid.UUID
    run_id: uuid.UUID | None
    actor: str


@dataclass(frozen=True, slots=True)
class ToolUsage:
    """Token and cost accounting for one successful tool call.

    ``cost_micros`` is actual spend. ``saved_cost_micros`` is what a cache hit avoided.
    ``None`` cost means no price is configured for the model; it is not zero.
    """

    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_micros: int | None = None
    saved_cost_micros: int = 0
    cached: bool = False
    attempts: int = 1
    latency_ms: int = 0

    def __post_init__(self) -> None:
        if self.input_tokens < 0 or self.output_tokens < 0:
            raise ValueError("token counts cannot be negative")
        if self.cost_micros is not None and self.cost_micros < 0:
            raise ValueError("cost_micros cannot be negative")
        if self.saved_cost_micros < 0:
            raise ValueError("saved_cost_micros cannot be negative")
        if self.attempts < 0:
            raise ValueError("attempts cannot be negative")
        if self.latency_ms < 0:
            raise ValueError("latency_ms cannot be negative")


@dataclass(frozen=True, slots=True)
class ToolResult:
    payload: dict[str, Any]
    usage: ToolUsage | None = None
