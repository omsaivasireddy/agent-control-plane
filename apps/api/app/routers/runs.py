import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.core.db import get_session
from app.core.digest import digest_args
from app.core.ratelimit import enforce_rate_limit
from app.core.roles import Role
from app.core.run_states import RunState
from app.core.security import Principal, require_roles
from app.models.action import Action
from app.models.run import Run
from app.routers.pagination import decode_cursor, encode_cursor
from app.schemas import (
    BudgetOut,
    CreateRunRequest,
    ReplayRunRequest,
    RunDetail,
    RunList,
    RunStepOut,
    RunSummary,
)
from app.services.budgets import SCOPE_RUN, get_run_budget, view_of
from app.services.replay import replay_run
from app.services.runs import (
    InvalidRunTransition,
    RunIdempotencyConflict,
    RunNotFound,
    cancel_run,
    create_run,
    load_run,
)

router = APIRouter(prefix="/v1", tags=["runs"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
Reader = Annotated[
    Principal,
    Depends(require_roles(Role.AGENT, Role.APPROVER, Role.ADMIN, Role.VIEWER)),
]
Submitter = Annotated[Principal, Depends(require_roles(Role.AGENT, Role.ADMIN))]


@router.post("/runs", status_code=status.HTTP_201_CREATED, response_model=RunDetail)
async def create_run_endpoint(
    payload: CreateRunRequest,
    response: Response,
    session: SessionDep,
    principal: Submitter,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> RunDetail:
    if not idempotency_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Idempotency-Key header is required",
        )
    await enforce_rate_limit(principal.tenant_id)
    try:
        result = await create_run(
            session,
            tenant_id=principal.tenant_id,
            steps=[step.model_dump() for step in payload.steps],
            idempotency_key=idempotency_key,
            actor=principal.label,
            limit_micros=payload.budget.limit_micros if payload.budget else None,
            limit_actions=payload.budget.limit_actions if payload.budget else None,
        )
    except RunIdempotencyConflict as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc

    await session.commit()
    response.status_code = (
        status.HTTP_201_CREATED if result.created else status.HTTP_200_OK
    )
    return await _run_detail(session, result.run)


@router.post(
    "/runs/{run_id}/replay",
    status_code=status.HTTP_201_CREATED,
    response_model=RunDetail,
)
async def replay_run_endpoint(
    run_id: uuid.UUID,
    payload: ReplayRunRequest,
    response: Response,
    session: SessionDep,
    principal: Submitter,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> RunDetail:
    """Re-run a recorded run with new step inputs, as a fresh governed run."""
    if not idempotency_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Idempotency-Key header is required",
        )
    await enforce_rate_limit(principal.tenant_id)
    overrides = {override.index: override.args for override in payload.overrides}
    try:
        result = await replay_run(
            session,
            tenant_id=principal.tenant_id,
            source_run_id=run_id,
            idempotency_key=idempotency_key,
            actor=principal.label,
            overrides=overrides,
            limit_micros=payload.budget.limit_micros if payload.budget else None,
            limit_actions=payload.budget.limit_actions if payload.budget else None,
        )
    except RunNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="run not found"
        ) from exc
    except RunIdempotencyConflict as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc

    await session.commit()
    response.status_code = (
        status.HTTP_201_CREATED if result.created else status.HTTP_200_OK
    )
    return await _run_detail(session, result.run)


@router.get("/runs", response_model=RunList)
async def list_runs(
    session: SessionDep,
    principal: Reader,
    state: RunState | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: str | None = None,
) -> RunList:
    statement = (
        select(Run)
        .where(Run.tenant_id == principal.tenant_id)
        .options(
            load_only(
                Run.id,
                Run.status,
                Run.next_step,
                Run.total_steps,
                Run.source_run_id,
                Run.error,
                Run.created_at,
                Run.updated_at,
            )
        )
    )
    if state is not None:
        statement = statement.where(Run.status == state.value)
    if cursor is not None:
        created_at, run_id = decode_cursor(cursor)
        statement = statement.where(
            tuple_(Run.created_at, Run.id) < tuple_(created_at, run_id)
        )
    statement = statement.order_by(Run.created_at.desc(), Run.id.desc()).limit(
        limit + 1
    )

    rows = list((await session.scalars(statement)).all())
    next_cursor = (
        encode_cursor(rows[limit - 1].created_at, rows[limit - 1].id)
        if len(rows) > limit
        else None
    )
    return RunList(
        items=[RunSummary.model_validate(row) for row in rows[:limit]],
        next_cursor=next_cursor,
    )


@router.get("/runs/{run_id}", response_model=RunDetail)
async def get_run(
    run_id: uuid.UUID,
    session: SessionDep,
    principal: Reader,
) -> RunDetail:
    try:
        run = await load_run(
            session, tenant_id=principal.tenant_id, run_id=run_id
        )
    except RunNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="run not found"
        ) from exc
    return await _run_detail(session, run)


@router.post("/runs/{run_id}/cancel", response_model=RunDetail)
async def cancel_run_endpoint(
    run_id: uuid.UUID,
    session: SessionDep,
    principal: Submitter,
) -> RunDetail:
    try:
        run = await cancel_run(
            session,
            tenant_id=principal.tenant_id,
            run_id=run_id,
            actor=principal.label,
        )
    except RunNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="run not found"
        ) from exc
    except InvalidRunTransition as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    await session.commit()
    return await _run_detail(session, run)


async def _run_detail(session: AsyncSession, run: Run) -> RunDetail:
    actions = {
        action.step_index: action
        for action in (
            await session.scalars(
                select(Action)
                .where(
                    Action.run_id == run.id,
                    Action.tenant_id == run.tenant_id,
                )
                .options(load_only(Action.id, Action.step_index, Action.state))
            )
        ).all()
        if action.step_index is not None
    }
    steps = []
    for index, step in enumerate(run.plan_json):
        action = actions.get(index)
        steps.append(
            RunStepOut(
                index=index,
                tool=step["tool"],
                args_digest=digest_args(step["args"]),
                state=action.state if action is not None else None,
                action_id=action.id if action is not None else None,
            )
        )
    run_budget = await get_run_budget(
        session, tenant_id=run.tenant_id, run_id=run.id
    )
    budget = (
        BudgetOut.model_validate(view_of(run_budget, scope=SCOPE_RUN))
        if run_budget is not None
        else None
    )
    summary = RunSummary.model_validate(run)
    return RunDetail(**summary.model_dump(), steps=steps, budget=budget)
