"""Local gateway benchmark: cache hit rate and cost avoided on repeated prompts.

Run from ``apps/api`` with Redis up (``make up``):

    python -m scripts.bench_gateway

The offline echo provider is used so the result is deterministic and needs no credentials. The
cache is the real Redis cache, with a unique prefix per run so old entries cannot skew the hit
rate. Prices are USD per million tokens; costs are reported in micro-USD (1e-6 USD).
"""

import asyncio
import json
import time
import uuid

from redis.asyncio import Redis

from app.core.config import settings
from app.gateway.cache import RedisCache
from app.gateway.pricing import PriceTable
from app.gateway.providers import EchoProvider
from app.gateway.router import Gateway
from app.gateway.types import CompletionRequest

UNIQUE_PROMPTS = 10
REPEATS = 100
PRICES = {"local-echo": {"input": 0.5, "output": 1.5}}


async def main() -> None:
    client = Redis.from_url(settings.redis_url, encoding="utf-8", decode_responses=True)
    cache = RedisCache(client, prefix=f"acp:bench:{uuid.uuid4().hex}:")
    gateway = Gateway(
        [EchoProvider()],
        cache=cache,
        prices=PriceTable(PRICES),
        retries=1,
        cache_ttl_seconds=60,
    )

    prompts = [f"repeated prompt number {index}" for index in range(UNIQUE_PROMPTS)]
    requests = [prompt for prompt in prompts for _ in range(REPEATS)]

    started = time.perf_counter()
    results = []
    for prompt in requests:
        results.append(
            await gateway.complete(
                CompletionRequest(prompt=prompt), cache_scope="bench-tenant"
            )
        )
    elapsed = time.perf_counter() - started

    hits = sum(1 for result in results if result.cached)
    cost_micros = sum(result.cost_micros or 0 for result in results)
    saved_micros = sum(result.saved_cost_micros for result in results)
    uncached_micros = cost_micros + saved_micros

    print(
        json.dumps(
            {
                "requests": len(requests),
                "unique_prompts": UNIQUE_PROMPTS,
                "cache_hits": hits,
                "cache_misses": len(requests) - hits,
                "cache_hit_rate": round(hits / len(requests), 4),
                "seconds": round(elapsed, 3),
                "requests_per_second": round(len(requests) / elapsed, 1),
                "cost_micros": cost_micros,
                "cost_usd": round(cost_micros / 1_000_000, 6),
                "uncached_cost_micros": uncached_micros,
                "uncached_cost_usd": round(uncached_micros / 1_000_000, 6),
                "saved_cost_micros": saved_micros,
                "saved_cost_usd": round(saved_micros / 1_000_000, 6),
                "saved_percent": round(100 * saved_micros / uncached_micros, 1)
                if uncached_micros
                else 0.0,
            },
            indent=2,
        )
    )
    await gateway.aclose()


if __name__ == "__main__":
    asyncio.run(main())
