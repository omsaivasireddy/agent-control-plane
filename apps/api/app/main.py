import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import engine, get_session
from app.core.metrics import (
    CONTENT_TYPE_LATEST,
    HTTP_REQUEST_DURATION,
    HTTP_REQUESTS,
    METRICS_PATH,
    render,
    route_template,
)
from app.core.tracing import init_tracing, shutdown_tracing
from app.routers import actions, admin, auth, budgets, runs, usage


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Spans are exported by a background processor; flush it on the way out.
    try:
        yield
    finally:
        shutdown_tracing()


app = FastAPI(title="Agent Control Plane", version="0.1.0", lifespan=lifespan)


@app.middleware("http")
async def metrics_middleware(request: Request, call_next):
    """Count and time every request by method and route template.

    The template (``/v1/actions/{action_id}``) is used instead of the raw path so ids do not
    explode label cardinality. The scrape endpoint itself is left out to keep it quiet.
    """
    if not settings.metrics_enabled or request.url.path == METRICS_PATH:
        return await call_next(request)
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        HTTP_REQUESTS.labels(request.method, route_template(request.scope), "500").inc()
        raise
    HTTP_REQUESTS.labels(
        request.method, route_template(request.scope), str(response.status_code)
    ).inc()
    HTTP_REQUEST_DURATION.labels(
        request.method, route_template(request.scope)
    ).observe(time.perf_counter() - started)
    return response


app.include_router(actions.router)
app.include_router(admin.router)
app.include_router(auth.router)
app.include_router(budgets.router)
app.include_router(runs.router)
app.include_router(usage.router)


@app.get(METRICS_PATH)
async def metrics() -> Response:
    if not settings.metrics_enabled:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="metrics are disabled"
        )
    return Response(content=render(), media_type=CONTENT_TYPE_LATEST)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/health/ready")
async def ready(session: Annotated[AsyncSession, Depends(get_session)]) -> dict[str, str]:
    await session.execute(text("SELECT 1"))
    return {"status": "ready"}


# Installed once at import: a no-op unless ACP_OTEL_ENABLED is set. The FastAPI middleware it
# adds must be in place before the app serves its first request.
init_tracing(app, engine, settings.otel_service_name)
