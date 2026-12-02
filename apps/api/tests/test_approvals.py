import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.policy import PolicyMode
from app.core.states import ActionState
from app.models.action import Action
from app.models.action_event import ActionEvent
from app.models.approval import Approval
from app.models.policy import Policy
from app.models.tenant import Tenant
from app.services.approvals import ApprovalDigestMismatch, decide_action
from app.services.ledger import ActionNotFound, InvalidTransition
from app.services.submission import submit_governed_action

SessionFactory = async_sessionmaker[AsyncSession]

ARGS = {"to": "ops@example.com", "amount": 42}


async def _tenant(db: SessionFactory, name: str = "acme") -> uuid.UUID:
    async with db() as session:
        tenant = Tenant(name=name)
        session.add(tenant)
        await session.commit()
        return tenant.id


async def _submit(
    db: SessionFactory,
    tenant_id: uuid.UUID,
    key: str = "key-1",
) -> tuple[uuid.UUID, str]:
    async with db() as session:
        result = await submit_governed_action(
            session,
            tenant_id=tenant_id,
            tool="email.send",
            args=ARGS,
            idempotency_key=key,
            actor="agent",
        )
        await session.commit()
        return result.action.id, result.action.args_digest


async def test_approve_records_decision_and_audit(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    action_id, digest = await _submit(db, tenant_id)

    async with db() as session:
        action = await decide_action(
            session,
            tenant_id=tenant_id,
            action_id=action_id,
            decision=ActionState.APPROVED,
            args_digest=digest,
            decided_by="api_key:approver",
            note="looks fine",
        )
        await session.commit()

    assert action.state == "approved"
    async with db() as session:
        approval = (await session.scalars(select(Approval))).one()
        assert approval.decision == "approved"
        assert approval.args_digest == digest
        assert approval.decided_by == "api_key:approver"
        events = (
            await session.scalars(select(ActionEvent).order_by(ActionEvent.id))
        ).all()
        assert [(event.from_state, event.to_state) for event in events] == [
            (None, "pending"),
            ("pending", "approved"),
        ]


async def test_changed_arguments_cannot_reuse_an_approval(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    action_id, digest = await _submit(db, tenant_id)

    async with db() as session:
        with pytest.raises(ApprovalDigestMismatch):
            await decide_action(
                session,
                tenant_id=tenant_id,
                action_id=action_id,
                decision=ActionState.APPROVED,
                args_digest="0" * 64,
                decided_by="api_key:approver",
            )
        await session.rollback()

    async with db() as session:
        assert (await session.get(Action, action_id)).state == "pending"
        assert await session.scalar(select(func.count()).select_from(Approval)) == 0
        assert digest != "0" * 64


async def test_reject_is_terminal(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    action_id, digest = await _submit(db, tenant_id)

    async with db() as session:
        await decide_action(
            session,
            tenant_id=tenant_id,
            action_id=action_id,
            decision=ActionState.REJECTED,
            args_digest=digest,
            decided_by="api_key:approver",
        )
        await session.commit()

    async with db() as session:
        with pytest.raises(InvalidTransition):
            await decide_action(
                session,
                tenant_id=tenant_id,
                action_id=action_id,
                decision=ActionState.APPROVED,
                args_digest=digest,
                decided_by="api_key:approver",
            )


async def test_decision_cannot_cross_tenants(db: SessionFactory) -> None:
    owner = await _tenant(db, "owner")
    other = await _tenant(db, "other")
    action_id, digest = await _submit(db, owner)

    async with db() as session:
        with pytest.raises(ActionNotFound):
            await decide_action(
                session,
                tenant_id=other,
                action_id=action_id,
                decision=ActionState.APPROVED,
                args_digest=digest,
                decided_by="api_key:approver",
            )


async def test_auto_approve_sets_policy_snapshot(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    async with db() as session:
        session.add(
            Policy(
                tenant_id=tenant_id,
                tool="email.send",
                mode=PolicyMode.AUTO_APPROVE.value,
                rules_json={},
            )
        )
        await session.commit()

    async with db() as session:
        result = await submit_governed_action(
            session,
            tenant_id=tenant_id,
            tool="email.send",
            args=ARGS,
            idempotency_key="auto-1",
            actor="agent",
        )
        await session.commit()

    assert result.action.state == "approved"
    assert result.action.policy_mode == "auto_approve"
    async with db() as session:
        events = (
            await session.scalars(select(ActionEvent).order_by(ActionEvent.id))
        ).all()
        assert events[-1].actor == "policy"
        assert (events[-1].from_state, events[-1].to_state) == ("pending", "approved")


async def test_blocked_action_is_audited(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    async with db() as session:
        session.add(
            Policy(
                tenant_id=tenant_id,
                tool="email.send",
                mode=PolicyMode.BLOCK.value,
                rules_json={},
            )
        )
        await session.commit()

    async with db() as session:
        result = await submit_governed_action(
            session,
            tenant_id=tenant_id,
            tool="email.send",
            args=ARGS,
            idempotency_key="blocked-1",
            actor="agent",
        )
        await session.commit()

    assert result.action.state == "blocked"
    async with db() as session:
        event = (
            await session.scalars(
                select(ActionEvent).order_by(ActionEvent.id.desc()).limit(1)
            )
        ).one()
        assert (event.from_state, event.to_state) == ("pending", "blocked")
        assert event.actor == "policy"


async def test_retry_does_not_reevaluate_a_changed_policy(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    async with db() as session:
        session.add(
            Policy(
                tenant_id=tenant_id,
                tool="email.send",
                mode=PolicyMode.AUTO_APPROVE.value,
                rules_json={},
            )
        )
        await session.commit()

    first = await _submit(db, tenant_id, key="stable-key")
    assert first[0]

    async with db() as session:
        policy = (await session.scalars(select(Policy))).one()
        policy.mode = PolicyMode.BLOCK.value
        await session.commit()

    async with db() as session:
        result = await submit_governed_action(
            session,
            tenant_id=tenant_id,
            tool="email.send",
            args=ARGS,
            idempotency_key="stable-key",
            actor="agent",
        )
        await session.commit()

    assert result.created is False
    assert result.action.id == first[0]
    assert result.action.state == "approved"
    assert result.action.policy_mode == "auto_approve"
