import asyncio
import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.states import ActionState
from app.models.action import Action
from app.models.action_event import ActionEvent
from app.models.tenant import Tenant
from app.services.ledger import (
    ActionNotFound,
    IdempotencyConflict,
    InvalidTransition,
    submit_action,
    transition_action,
)

SessionFactory = async_sessionmaker[AsyncSession]

ARGS = {"to": "ops@example.com", "subject": "Refund", "amount": 42}


async def _tenant(db: SessionFactory, name: str = "acme") -> uuid.UUID:
    async with db() as session:
        tenant = Tenant(name=name)
        session.add(tenant)
        await session.commit()
        return tenant.id


async def _action_id(db: SessionFactory, tenant_id: uuid.UUID, key: str = "key-1") -> uuid.UUID:
    async with db() as session:
        result = await submit_action(
            session,
            tenant_id=tenant_id,
            tool="email.send",
            args=ARGS,
            idempotency_key=key,
        )
        await session.commit()
        return result.action.id


async def test_parallel_duplicate_submits_insert_one_action(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)

    async def submit() -> tuple[bool, uuid.UUID]:
        async with db() as session:
            result = await submit_action(
                session,
                tenant_id=tenant_id,
                tool="email.send",
                args=ARGS,
                idempotency_key="retry-me",
            )
            await session.commit()
            return result.created, result.action.id

    results = await asyncio.gather(*(submit() for _ in range(20)))

    assert sum(1 for created, _ in results if created) == 1
    assert len({action_id for _, action_id in results}) == 1

    async with db() as session:
        assert await session.scalar(select(func.count()).select_from(Action)) == 1
        events = (await session.scalars(select(ActionEvent))).all()
        assert [(event.from_state, event.to_state) for event in events] == [(None, "pending")]


async def test_reused_key_with_different_arguments_is_rejected(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    await _action_id(db, tenant_id)

    async with db() as session:
        with pytest.raises(IdempotencyConflict):
            await submit_action(
                session,
                tenant_id=tenant_id,
                tool="email.send",
                args={**ARGS, "amount": 999},
                idempotency_key="key-1",
            )


async def test_same_key_is_scoped_per_tenant(db: SessionFactory) -> None:
    first = await _tenant(db, "first")
    second = await _tenant(db, "second")

    async with db() as session:
        one = await submit_action(
            session,
            tenant_id=first,
            tool="email.send",
            args=ARGS,
            idempotency_key="shared-key",
        )
        two = await submit_action(
            session,
            tenant_id=second,
            tool="email.send",
            args=ARGS,
            idempotency_key="shared-key",
        )
        await session.commit()

    assert one.created is True
    assert two.created is True
    assert one.action.id != two.action.id


async def test_transitions_are_audited(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    action_id = await _action_id(db, tenant_id)

    async with db() as session:
        await transition_action(
            session,
            tenant_id=tenant_id,
            action_id=action_id,
            to_state=ActionState.APPROVED,
            actor="approver",
        )
        await transition_action(
            session,
            tenant_id=tenant_id,
            action_id=action_id,
            to_state=ActionState.RUNNING,
            actor="worker",
        )
        await transition_action(
            session,
            tenant_id=tenant_id,
            action_id=action_id,
            to_state=ActionState.SUCCEEDED,
            actor="worker",
        )
        await session.commit()

    async with db() as session:
        events = (
            await session.scalars(select(ActionEvent).order_by(ActionEvent.id))
        ).all()
        assert [(event.from_state, event.to_state) for event in events] == [
            (None, "pending"),
            ("pending", "approved"),
            ("approved", "running"),
            ("running", "succeeded"),
        ]
        assert events[-1].actor == "worker"
        assert (await session.get(Action, action_id)).state == "succeeded"


async def test_invalid_transition_is_rejected_and_state_is_unchanged(
    db: SessionFactory,
) -> None:
    tenant_id = await _tenant(db)
    action_id = await _action_id(db, tenant_id)

    async with db() as session:
        with pytest.raises(InvalidTransition):
            await transition_action(
                session,
                tenant_id=tenant_id,
                action_id=action_id,
                to_state=ActionState.SUCCEEDED,
                actor="worker",
            )
        await session.rollback()

    async with db() as session:
        assert (await session.get(Action, action_id)).state == "pending"
        assert await session.scalar(select(func.count()).select_from(ActionEvent)) == 1


async def test_concurrent_transitions_serialise_on_the_row(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    action_id = await _action_id(db, tenant_id)

    async def approve() -> str:
        async with db() as session:
            try:
                await transition_action(
                    session,
                    tenant_id=tenant_id,
                    action_id=action_id,
                    to_state=ActionState.APPROVED,
                    actor="approver",
                )
                await session.commit()
                return "won"
            except InvalidTransition:
                await session.rollback()
                return "lost"

    results = await asyncio.gather(approve(), approve())

    assert sorted(results) == ["lost", "won"]
    async with db() as session:
        events = (await session.scalars(select(ActionEvent))).all()
        assert [(event.from_state, event.to_state) for event in events] == [
            (None, "pending"),
            ("pending", "approved"),
        ]


async def test_transition_cannot_cross_tenants(db: SessionFactory) -> None:
    owner = await _tenant(db, "owner")
    other = await _tenant(db, "other")
    action_id = await _action_id(db, owner)

    async with db() as session:
        with pytest.raises(ActionNotFound):
            await transition_action(
                session,
                tenant_id=other,
                action_id=action_id,
                to_state=ActionState.APPROVED,
                actor="intruder",
            )
