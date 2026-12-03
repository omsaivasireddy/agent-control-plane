"""Tenant budget: read the current spend, or set the tenant's limits.

The limits are evaluated at execution time by the worker (see ``services.budgets``); this
surface only reads and configures the tenant-scoped row.
"""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.roles import Role
from app.core.security import Principal, require_roles
from app.schemas import BudgetOut, SetBudgetRequest
from app.services.budgets import (
    SCOPE_TENANT,
    get_tenant_budget,
    set_tenant_budget,
    view_of,
)

router = APIRouter(prefix="/v1", tags=["budgets"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
Reader = Annotated[
    Principal,
    Depends(require_roles(Role.AGENT, Role.APPROVER, Role.ADMIN, Role.VIEWER)),
]
Admin = Annotated[Principal, Depends(require_roles(Role.ADMIN))]


@router.get("/budget", response_model=BudgetOut)
async def get_budget(session: SessionDep, principal: Reader) -> BudgetOut:
    """Return the caller tenant's budget. A missing row reads as unlimited."""
    budget = await get_tenant_budget(session, tenant_id=principal.tenant_id)
    return BudgetOut.model_validate(view_of(budget, scope=SCOPE_TENANT))


@router.put("/budget", response_model=BudgetOut)
async def put_budget(
    payload: SetBudgetRequest, session: SessionDep, principal: Admin
) -> BudgetOut:
    """Create or update the caller tenant's limits. Counters are never reset by this."""
    budget = await set_tenant_budget(
        session,
        tenant_id=principal.tenant_id,
        limit_micros=payload.limit_micros,
        limit_actions=payload.limit_actions,
    )
    await session.commit()
    return BudgetOut.model_validate(view_of(budget, scope=SCOPE_TENANT))
