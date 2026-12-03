"""Local benchmark: submit latency, duplicate suppression and run throughput.

Run from ``apps/api`` against a migrated local Postgres:

    python -m scripts.bench

It talks to the FastAPI app in-process (ASGI transport), so the numbers include routing,
validation, auth, policy and Postgres, but not the network or uvicorn. Use them for relative
comparisons on the same machine, not as a capacity claim.
"""

import asyncio
import json
import sys
import time
import uuid

from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.core.db import SessionLocal
from app.core.policy import PolicyMode
from app.core.roles import Role
from app.core.security import generate_api_key, hash_api_key
from app.main import app
from app.models.action import Action
from app.models.api_key import ApiKey
from app.models.policy import Policy
from app.models.run import Run
from app.models.tenant import Tenant
from app.services.runs import create_run
from app.workers.runner import run_once

SEQUENTIAL_REQUESTS = 200
PARALLEL_DUPLICATES = 50
RUN_STEPS = 20


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = round(fraction * (len(ordered) - 1))
    return ordered[index]


async def bootstrap() -> tuple[uuid.UUID, str]:
    name = f"bench-{uuid.uuid4().hex[:8]}"
    raw_key = generate_api_key()
    async with SessionLocal() as session:
        tenant = Tenant(name=name)
        session.add(tenant)
        await session.flush()
        session.add(
            ApiKey(
                tenant_id=tenant.id,
                name="bench-agent",
                key_hash=hash_api_key(raw_key),
                role=Role.AGENT.value,
            )
        )
        session.add(
            Policy(
                tenant_id=tenant.id,
                tool="echo",
                mode=PolicyMode.AUTO_APPROVE.value,
                rules_json={},
            )
        )
        await session.commit()
        return tenant.id, raw_key


async def main() -> None:
    tenant_id, raw_key = await bootstrap()
    headers = {"Authorization": f"Bearer {raw_key}"}
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://bench") as client:
        for index in range(10):
            await client.post(
                "/v1/actions",
                json={"tool": "echo", "args": {"i": index}},
                headers={**headers, "Idempotency-Key": f"warmup-{index}"},
            )

        latencies: list[float] = []
        for index in range(SEQUENTIAL_REQUESTS):
            started = time.perf_counter()
            response = await client.post(
                "/v1/actions",
                json={"tool": "echo", "args": {"i": index}},
                headers={**headers, "Idempotency-Key": f"seq-{index}"},
            )
            latencies.append((time.perf_counter() - started) * 1000)
            response.raise_for_status()

        duplicate_key = f"duplicate-{uuid.uuid4()}"
        duplicates = await asyncio.gather(
            *[
                client.post(
                    "/v1/actions",
                    json={"tool": "echo", "args": {"i": 1}},
                    headers={**headers, "Idempotency-Key": duplicate_key},
                )
                for _ in range(PARALLEL_DUPLICATES)
            ]
        )
        created = sum(1 for response in duplicates if response.status_code == 201)
        replayed = sum(1 for response in duplicates if response.status_code == 200)

    async with SessionLocal() as session:
        stored = await session.scalar(
            select(func.count())
            .select_from(Action)
            .where(Action.tenant_id == tenant_id, Action.idempotency_key == duplicate_key)
        )

    steps = [{"tool": "echo", "args": {"i": index}} for index in range(RUN_STEPS)]
    async with SessionLocal() as session:
        result = await create_run(
            session,
            tenant_id=tenant_id,
            steps=steps,
            idempotency_key=f"bench-run-{uuid.uuid4()}",
            actor="bench",
        )
        await session.commit()
        run_id = result.run.id

    started = time.perf_counter()
    worked = await run_once(SessionLocal, worker_id="bench-worker")
    run_seconds = time.perf_counter() - started

    async with SessionLocal() as session:
        run = await session.get(Run, run_id)
        run_status = run.status if run is not None else "missing"

    if not worked or run_status != "succeeded":
        print(
            "warning: this process did not own the run; stop the worker service "
            "(docker compose stop worker) for an accurate measurement",
            file=sys.stderr,
        )

    print(
        json.dumps(
            {
                "submit": {
                    "count": len(latencies),
                    "p50_ms": round(percentile(latencies, 0.50), 2),
                    "p95_ms": round(percentile(latencies, 0.95), 2),
                    "p99_ms": round(percentile(latencies, 0.99), 2),
                },
                "duplicates": {
                    "parallel": PARALLEL_DUPLICATES,
                    "created": created,
                    "replayed": replayed,
                    "rows": stored,
                },
                "run": {
                    "steps": RUN_STEPS,
                    "status": run_status,
                    "seconds": round(run_seconds, 3),
                    "steps_per_second": round(RUN_STEPS / run_seconds, 1),
                },
                "tenant": str(tenant_id),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
