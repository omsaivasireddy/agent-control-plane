import base64
import binascii
import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.roles import Role
from app.core.security import Principal, require_roles
from app.core.states import ActionState
from app.models.action import Action
from app.schemas import (
    ActionDetail,
    ActionList,
    ActionSummary,
    DecisionRequest,
    SubmitActionRequest,
)
from app.services.approvals import ApprovalDigestMismatch, decide_action
from app.services.ledger import ActionNotFound, IdempotencyConflict, InvalidTransition
from app.services.submission import submit_governed_action

router = APIRouter(prefix="/v1", tags=["actions"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
Reader = Annotated[
    Principal,
    Depends(require_roles(Role.AGENT, Role.APPROVER, Role.ADMIN, Role.VIEWER)),
]
Submitter = Annotated[Principal, Depends(require_roles(Role.AGENT, Role.ADMIN))]
Decider = Annotated[Principal, Depends(require_roles(Role.APPROVER, Role.ADMIN))]


@router.post("/actions", status_code=status.HTTP_201_CREATED, response_model=ActionDetail)
async def submit_action(
    payload: SubmitActionRequest,
    response: Response,
    session: SessionDep,
    principal: Submitter,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> Action:
    if not idempotency_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Idempotency-Key header is required",
        )
    try:
        result = await submit_governed_action(
            session,
            tenant_id=principal.tenant_id,
            tool=payload.tool,
            args=payload.args,
            idempotency_key=idempotency_key,
            actor=principal.label,
            run_id=payload.run_id,
        )
    except IdempotencyConflict as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc

    await session.commit()
    response.status_code = (
        status.HTTP_201_CREATED if result.created else status.HTTP_200_OK
    )
    return result.action


@router.get("/actions", response_model=ActionList)
async def list_actions(
    session: SessionDep,
    principal: Reader,
    state: ActionState | None = None,
    run_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: str | None = None,
) -> ActionList:
    statement = select(Action).where(Action.tenant_id == principal.tenant_id)
    if state is not None:
        statement = statement.where(Action.state == state.value)
    if run_id is not None:
        statement = statement.where(Action.run_id == run_id)
    if cursor is not None:
        created_at, action_id = _decode_cursor(cursor)
        statement = statement.where(
            tuple_(Action.created_at, Action.id) < tuple_(created_at, action_id)
        )
    statement = statement.order_by(
        Action.created_at.desc(), Action.id.desc()
    ).limit(limit + 1)

    rows = list((await session.scalars(statement)).all())
    next_cursor = _encode_cursor(rows[limit - 1]) if len(rows) > limit else None
    return ActionList(
        items=[ActionSummary.model_validate(row) for row in rows[:limit]],
        next_cursor=next_cursor,
    )


@router.get("/actions/{action_id}", response_model=ActionDetail)
async def get_action(
    action_id: uuid.UUID,
    session: SessionDep,
    principal: Reader,
) -> Action:
    action = (
        await session.execute(
            select(Action).where(
                Action.id == action_id, Action.tenant_id == principal.tenant_id
            )
        )
    ).scalar_one_or_none()
    if action is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="action not found"
        )
    return action


@router.post("/actions/{action_id}/approve", response_model=ActionDetail)
async def approve_action(
    action_id: uuid.UUID,
    payload: DecisionRequest,
    session: SessionDep,
    principal: Decider,
) -> Action:
    return await _decide(session, principal, action_id, payload, ActionState.APPROVED)


@router.post("/actions/{action_id}/reject", response_model=ActionDetail)
async def reject_action(
    action_id: uuid.UUID,
    payload: DecisionRequest,
    session: SessionDep,
    principal: Decider,
) -> Action:
    return await _decide(session, principal, action_id, payload, ActionState.REJECTED)


async def _decide(
    session: AsyncSession,
    principal: Principal,
    action_id: uuid.UUID,
    payload: DecisionRequest,
    target: ActionState,
) -> Action:
    try:
        action = await decide_action(
            session,
            tenant_id=principal.tenant_id,
            action_id=action_id,
            decision=target,
            args_digest=payload.args_digest,
            decided_by=principal.label,
            note=payload.note,
        )
    except ActionNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    except (ApprovalDigestMismatch, InvalidTransition) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc

    await session.commit()
    return action


def _encode_cursor(action: Action) -> str:
    raw = f"{action.created_at.isoformat()}|{action.id}"
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii")


def _decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8")
        created_at, action_id = raw.split("|", 1)
        return datetime.fromisoformat(created_at), uuid.UUID(action_id)
    except (binascii.Error, UnicodeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="invalid cursor"
        ) from exc
