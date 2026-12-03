"""Exact-match response cache.

The cache is an optimisation, never a correctness dependency: a Redis outage degrades to a
cache miss. Tests use ``InMemoryCache``; production uses ``RedisCache``.
"""

import logging
import time
from collections.abc import Callable
from typing import Protocol

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.gateway.types import CompletionResponse

logger = logging.getLogger("acp.gateway.cache")


class ResponseCache(Protocol):
    async def get(self, key: str) -> CompletionResponse | None: ...

    async def set(
        self, key: str, response: CompletionResponse, ttl_seconds: int
    ) -> None: ...

    async def aclose(self) -> None: ...


class NullCache:
    async def get(self, key: str) -> CompletionResponse | None:
        return None

    async def set(
        self, key: str, response: CompletionResponse, ttl_seconds: int
    ) -> None:
        return None

    async def aclose(self) -> None:
        return None


class InMemoryCache:
    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._values: dict[str, tuple[float, str]] = {}

    async def get(self, key: str) -> CompletionResponse | None:
        item = self._values.get(key)
        if item is None:
            return None
        expires_at, raw = item
        if expires_at <= self._clock():
            self._values.pop(key, None)
            return None
        try:
            return CompletionResponse.from_json(raw)
        except (KeyError, TypeError, ValueError):
            self._values.pop(key, None)
            return None

    async def set(
        self, key: str, response: CompletionResponse, ttl_seconds: int
    ) -> None:
        if ttl_seconds <= 0:
            return
        self._values[key] = (
            self._clock() + ttl_seconds,
            response.to_json(),
        )

    async def aclose(self) -> None:
        self._values.clear()

    def clear(self) -> None:
        self._values.clear()


class RedisCache:
    def __init__(self, client: Redis, *, prefix: str = "acp:llm:v1:") -> None:
        self._client = client
        self._prefix = prefix

    def _key(self, key: str) -> str:
        return f"{self._prefix}{key}"

    async def get(self, key: str) -> CompletionResponse | None:
        try:
            raw = await self._client.get(self._key(key))
        except RedisError as exc:
            logger.debug("gateway cache get failed: %s", exc)
            return None
        if raw is None:
            return None
        try:
            return CompletionResponse.from_json(raw)
        except (KeyError, TypeError, ValueError):
            return None

    async def set(
        self, key: str, response: CompletionResponse, ttl_seconds: int
    ) -> None:
        if ttl_seconds <= 0:
            return
        try:
            await self._client.set(
                self._key(key), response.to_json(), ex=ttl_seconds
            )
        except RedisError as exc:
            logger.debug("gateway cache set failed: %s", exc)

    async def aclose(self) -> None:
        await self._client.aclose()
