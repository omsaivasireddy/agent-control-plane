"""Tenant-scoped usage metering for the LLM gateway."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.roles import Role
from app.core.security import Principal, require_roles
from app.schemas import UsageSummary
from app.services.usage import summarize_usage

router = APIRouter(prefix="/v1", tags=["usage"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
Reader = Annotated[
    Principal,
    Depends(require_roles(Role.AGENT, Role.APPROVER, Role.ADMIN, Role.VIEWER)),
]


@router.get("/usage", response_model=UsageSummary)
async def get_usage(
    session: SessionDep,
    principal: Reader,
    since: datetime | None = None,
    until: datetime | None = None,
) -> UsageSummary:
    if since is not None and since.tzinfo is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="since must include a timezone",
        )
    if until is not None and until.tzinfo is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="until must include a timezone",
        )
    if since is not None and until is not None and since >= until:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="since must be earlier than until",
        )
    totals = await summarize_usage(
        session, tenant_id=principal.tenant_id, since=since, until=until
    )
    return UsageSummary(
        calls=totals.calls,
        cached_calls=totals.cached_calls,
        cache_hit_rate=round(totals.cache_hit_rate, 4),
        input_tokens=totals.input_tokens,
        output_tokens=totals.output_tokens,
        cost_micros=totals.cost_micros,
        unpriced_calls=totals.unpriced_calls,
        saved_cost_micros=totals.saved_cost_micros,
    )
