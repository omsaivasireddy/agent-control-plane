"""Best-effort submission rate limiting.

Counters live in Redis and are a protection, never a correctness gate. If Redis is
unavailable the limiter fails open (allows the request), because losing the ability to rate
limit must not take the ledger down with it. The limiter is disabled by default and enabled
with ``ACP_RATE_LIMIT_ENABLED=true``; tests use ``InMemoryRateLimiter``.
"""

import logging
import time
import uuid
from collections.abc import Callable
from typing import Protocol

from fastapi import HTTPException, status

from app.core.config import settings as app_settings

logger = logging.getLogger("acp.ratelimit")

PREFIX = "acp:rl:v1:"


class RateLimiter(Protocol):
    async def hit(self, key: str) -> bool:
        """Charge one request. Returns ``True`` when it is within the limit."""
        ...

    async def aclose(self) -> None: ...


class NullRateLimiter:
    """Allows everything. Used when limiting is disabled."""

    async def hit(self, key: str) -> bool:
        return True

    async def aclose(self) -> None:
        return None


class InMemoryRateLimiter:
    """Fixed-window limiter with the same semantics as the Redis one, for tests."""

    def __init__(
        self,
        *,
        limit: int,
        window_seconds: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._limit = limit
        self._window = window_seconds
        self._clock = clock
        self._counts: dict[str, int] = {}

    async def hit(self, key: str) -> bool:
        window = int(self._clock() // self._window)
        bucket = f"{key}:{window}"
        count = self._counts.get(bucket, 0) + 1
        self._counts[bucket] = count
        if len(self._counts) > 4096:  # drop closed windows so a long test cannot grow forever
            self._counts = {
                name: value
                for name, value in self._counts.items()
                if name.rsplit(":", 1)[-1] == str(window)
            }
        return count <= self._limit

    async def aclose(self) -> None:
        self._counts.clear()


class RedisRateLimiter:
    """Fixed-window limiter on Redis. A Redis error fails open."""

    def __init__(
        self,
        client: "object",
        *,
        limit: int,
        window_seconds: int,
        prefix: str = PREFIX,
    ) -> None:
        self._client = client
        self._limit = limit
        self._window = window_seconds
        self._prefix = prefix

    async def hit(self, key: str) -> bool:
        from redis.exceptions import RedisError

        window = int(time.time() // self._window)
        redis_key = f"{self._prefix}{key}:{window}"
        try:
            count = await self._client.incr(redis_key)
            if count == 1:
                await self._client.expire(redis_key, self._window + 1)
        except RedisError as exc:
            logger.debug("rate limiter unavailable, failing open: %s", exc)
            return True
        return int(count) <= self._limit

    async def aclose(self) -> None:
        await self._client.aclose()


_limiter: RateLimiter | None = None


def build_rate_limiter() -> RateLimiter:
    if not app_settings.rate_limit_enabled:
        return NullRateLimiter()
    # Imported lazily so a deployment without rate limits does not need Redis.
    import redis.asyncio as redis

    client = redis.from_url(
        app_settings.redis_url, encoding="utf-8", decode_responses=True
    )
    return RedisRateLimiter(
        client,
        limit=app_settings.rate_limit_requests,
        window_seconds=app_settings.rate_limit_window_seconds,
    )


def get_rate_limiter() -> RateLimiter:
    global _limiter
    if _limiter is None:
        _limiter = build_rate_limiter()
    return _limiter


def configure_rate_limiter(limiter: RateLimiter) -> None:
    """Test/embedding hook: use a pre-built limiter instead of the settings one."""
    global _limiter
    _limiter = limiter


def reset_rate_limiter() -> None:
    global _limiter
    _limiter = None


async def enforce_rate_limit(tenant_id: uuid.UUID) -> None:
    """Charge one submission against the tenant's window. Raises 429 when it is exhausted."""
    raw_key = str(tenant_id)
    if not await get_rate_limiter().hit(raw_key):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="submission rate limit exceeded",
            headers={"Retry-After": str(app_settings.rate_limit_window_seconds)},
        )
