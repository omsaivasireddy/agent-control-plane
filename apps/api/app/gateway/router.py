"""Gateway routing: retries, fallback, cache and cost accounting.

Retries are safe here because a completion is read-only. The router tries providers in order;
a transient error is retried on the same provider, a non-transient error moves to the next
provider, and a cache hit never calls a provider at all.

Cache entries are scoped by the caller. The gateway does not know what a tenant is, but a
completion cache keyed only by prompt would let one tenant read another tenant's response, so
``complete`` requires an explicit scope and refuses an empty one.
"""

import asyncio
import logging
import time
from collections.abc import Sequence

from app.core.digest import digest_args
from app.gateway.cache import ResponseCache
from app.gateway.pricing import PriceTable
from app.gateway.providers import Provider
from app.gateway.types import (
    AllProvidersFailed,
    CompletionRequest,
    CompletionResponse,
    GatewayResult,
    NoProvidersConfigured,
    ProviderError,
)

logger = logging.getLogger("acp.gateway")


class Gateway:
    def __init__(
        self,
        providers: Sequence[Provider],
        *,
        cache: ResponseCache,
        prices: PriceTable,
        retries: int = 2,
        retry_backoff_seconds: float = 0.0,
        cache_ttl_seconds: int = 300,
    ) -> None:
        if not providers:
            raise NoProvidersConfigured("at least one gateway provider is required")
        if retries < 0:
            raise ValueError("retries cannot be negative")
        if retry_backoff_seconds < 0:
            raise ValueError("retry_backoff_seconds cannot be negative")
        if cache_ttl_seconds < 1:
            raise ValueError("cache_ttl_seconds must be positive")
        self._providers = tuple(providers)
        self._cache = cache
        self._prices = prices
        self._retries = retries
        self._retry_backoff_seconds = retry_backoff_seconds
        self._cache_ttl_seconds = cache_ttl_seconds

    async def complete(
        self, request: CompletionRequest, *, cache_scope: str
    ) -> GatewayResult:
        if not cache_scope:
            raise ValueError("cache_scope is required so cached responses stay tenant-scoped")
        key = digest_args({"scope": cache_scope, **request.cache_payload()})
        if request.cache:
            cached = await self._cache.get(key)
            if cached is not None:
                # Recompute the avoided cost with the current price table so a price change
                # does not leave stale savings in the cache payload.
                saved = self._prices.cost_micros(
                    cached.model, cached.input_tokens, cached.output_tokens
                )
                return GatewayResult(
                    text=cached.text,
                    model=cached.model,
                    provider=cached.provider,
                    input_tokens=cached.input_tokens,
                    output_tokens=cached.output_tokens,
                    cost_micros=0,
                    saved_cost_micros=saved or 0,
                    cached=True,
                    attempts=0,
                    latency_ms=0,
                )

        errors: list[str] = []
        attempts = 0
        started = time.perf_counter()
        for provider in self._providers:
            for attempt in range(self._retries + 1):
                attempts += 1
                try:
                    response = await provider.complete(request)
                except ProviderError as exc:
                    errors.append(f"{provider.name}: {exc}")
                    if not exc.transient:
                        break
                    if attempt < self._retries:
                        await asyncio.sleep(
                            self._retry_backoff_seconds * (attempt + 1)
                        )
                    continue
                except Exception as exc:  # noqa: BLE001 - a broken adapter must not stop fallback
                    # Adapters are supposed to raise ProviderError. If one leaks another
                    # exception, treat it as a non-transient provider failure and try the next
                    # provider rather than failing the whole gateway on a programming error.
                    logger.warning(
                        "gateway provider %s raised %s: %s",
                        provider.name,
                        type(exc).__name__,
                        exc,
                    )
                    errors.append(f"{provider.name}: {type(exc).__name__}: {exc}")
                    break

                latency_ms = max(0, int((time.perf_counter() - started) * 1000))
                cost = self._prices.cost_micros(
                    response.model, response.input_tokens, response.output_tokens
                )
                completion = CompletionResponse(
                    text=response.text,
                    model=response.model,
                    provider=provider.name,
                    input_tokens=response.input_tokens,
                    output_tokens=response.output_tokens,
                    cost_micros=cost,
                )
                if request.cache:
                    await self._cache.set(key, completion, self._cache_ttl_seconds)
                return GatewayResult(
                    text=completion.text,
                    model=completion.model,
                    provider=completion.provider,
                    input_tokens=completion.input_tokens,
                    output_tokens=completion.output_tokens,
                    cost_micros=cost,
                    saved_cost_micros=0,
                    cached=False,
                    attempts=attempts,
                    latency_ms=latency_ms,
                )

        raise AllProvidersFailed(errors)

    async def aclose(self) -> None:
        for provider in self._providers:
            await provider.aclose()
        await self._cache.aclose()
