"""The ``llm.complete`` tool handler.

Agents submit a normal governed action with this tool name. The worker calls the handler after
the action is approved; the handler routes the completion through the gateway and returns both
the response payload and the usage the worker records atomically with the action outcome.
"""

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.core.tooling import ToolContext, ToolResult, ToolUsage
from app.gateway.runtime import get_gateway
from app.gateway.types import CompletionRequest


class CompletionArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: str = Field(min_length=1, max_length=100_000)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    system: str | None = Field(default=None, max_length=20_000)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_tokens: int = Field(default=512, ge=1, le=32_000)
    cache: bool = True


async def llm_complete(
    args: Mapping[str, Any], context: ToolContext
) -> ToolResult:
    parsed = CompletionArgs.model_validate(args)
    request = CompletionRequest(
        prompt=parsed.prompt,
        model=parsed.model,
        system=parsed.system,
        temperature=parsed.temperature,
        max_tokens=parsed.max_tokens,
        cache=parsed.cache,
    )
    result = await get_gateway().complete(
        request, cache_scope=str(context.tenant_id)
    )
    usage = ToolUsage(
        provider=result.provider,
        model=result.model,
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        cost_micros=result.cost_micros,
        saved_cost_micros=result.saved_cost_micros,
        cached=result.cached,
        attempts=result.attempts,
        latency_ms=result.latency_ms,
    )
    return ToolResult(
        payload={
            "text": result.text,
            "model": result.model,
            "provider": result.provider,
            "cached": result.cached,
            "usage": {
                "input_tokens": result.input_tokens,
                "output_tokens": result.output_tokens,
                "cost_micros": result.cost_micros,
                "saved_cost_micros": result.saved_cost_micros,
            },
        },
        usage=usage,
    )
