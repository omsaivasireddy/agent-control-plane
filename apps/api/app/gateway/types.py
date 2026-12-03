"""Gateway request/response types and the errors providers raise.

Providers are deliberately small: they translate one request into one provider call and either
return token usage or raise a typed error. Routing, retries, fallback, caching and pricing live
in ``router.py`` so every provider behaves the same way.
"""

import json
from dataclasses import asdict, dataclass
from typing import Any


class GatewayError(Exception):
    """Base class for gateway failures."""


class NoProvidersConfigured(GatewayError):
    """No provider was configured, so the gateway cannot serve a request."""


class AllProvidersFailed(GatewayError):
    """Every provider failed. The message contains the per-provider reasons."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = tuple(errors)
        detail = "; ".join(errors) if errors else "no attempt was made"
        super().__init__(f"all gateway providers failed: {detail}")


class ProviderError(GatewayError):
    """A provider rejected or failed a request."""

    def __init__(self, message: str, *, transient: bool) -> None:
        super().__init__(message)
        self.transient = transient


class TransientProviderError(ProviderError):
    """A timeout, 429 or 5xx: retrying the same provider may succeed."""

    def __init__(self, message: str) -> None:
        super().__init__(message, transient=True)


class InvalidProviderRequest(ProviderError):
    """A 4xx request error: retrying the same provider will not help."""

    def __init__(self, message: str) -> None:
        super().__init__(message, transient=False)


class ProviderResponseError(ProviderError):
    """The provider returned a body the gateway cannot parse."""

    def __init__(self, message: str) -> None:
        super().__init__(message, transient=False)


@dataclass(frozen=True, slots=True)
class CompletionRequest:
    prompt: str
    model: str | None = None
    system: str | None = None
    temperature: float = 0.0
    max_tokens: int = 512
    cache: bool = True

    def __post_init__(self) -> None:
        if not self.prompt:
            raise ValueError("prompt cannot be empty")
        if self.temperature < 0 or self.temperature > 2:
            raise ValueError("temperature must be between 0 and 2")
        if self.max_tokens < 1:
            raise ValueError("max_tokens must be positive")

    def cache_payload(self) -> dict[str, Any]:
        return {
            "prompt": self.prompt,
            "model": self.model,
            "system": self.system,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }


@dataclass(frozen=True, slots=True)
class ProviderResponse:
    text: str
    model: str
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True, slots=True)
class CompletionResponse:
    """A successful completion as stored in the cache."""

    text: str
    model: str
    provider: str
    input_tokens: int
    output_tokens: int
    cost_micros: int | None

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_json(cls, raw: str | bytes) -> "CompletionResponse":
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        data = json.loads(raw)
        return cls(
            text=str(data["text"]),
            model=str(data["model"]),
            provider=str(data["provider"]),
            input_tokens=int(data["input_tokens"]),
            output_tokens=int(data["output_tokens"]),
            cost_micros=None
            if data.get("cost_micros") is None
            else int(data["cost_micros"]),
        )


@dataclass(frozen=True, slots=True)
class GatewayResult:
    text: str
    model: str
    provider: str
    input_tokens: int
    output_tokens: int
    cost_micros: int | None
    saved_cost_micros: int
    cached: bool
    attempts: int
    latency_ms: int
