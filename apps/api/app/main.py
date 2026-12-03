from typing import Annotated

from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.routers import actions, admin, auth, budgets, runs, usage

app = FastAPI(title="Agent Control Plane", version="0.1.0")
app.include_router(actions.router)
app.include_router(admin.router)
app.include_router(auth.router)
app.include_router(budgets.router)
app.include_router(runs.router)
app.include_router(usage.router)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/health/ready")
async def ready(session: Annotated[AsyncSession, Depends(get_session)]) -> dict[str, str]:
    await session.execute(text("SELECT 1"))
    return {"status": "ready"}
