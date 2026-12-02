from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import settings

_TABLES = "action_events, actions, runs, tenants"


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    """A real Postgres engine. Tests that need a database never mock it."""
    eng = create_async_engine(settings.database_url, pool_size=20, max_overflow=10)
    try:
        async with eng.connect() as connection:
            await connection.execute(text("SELECT 1"))
    except OperationalError:
        await eng.dispose()
        pytest.fail(
            "Postgres is not reachable at ACP_DATABASE_URL. Run `make up` and `make migrate`."
        )
    yield eng
    await eng.dispose()


@pytest.fixture
async def db(engine: AsyncEngine) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Session factory over a truncated ledger. One clean slate per test."""
    try:
        async with engine.begin() as connection:
            await connection.execute(text(f"TRUNCATE {_TABLES} RESTART IDENTITY CASCADE"))
    except ProgrammingError:
        pytest.fail("Ledger tables are missing. Run `make migrate` first.")
    yield async_sessionmaker(engine, expire_on_commit=False)
