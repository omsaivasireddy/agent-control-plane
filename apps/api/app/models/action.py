import uuid
from datetime import datetime
from typing import Any, ClassVar

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.policy import policy_modes_sql_list
from app.core.states import ActionState, states_sql_list


class Action(Base):
    """One governed tool call.

    ``(tenant_id, idempotency_key)`` is unique in Postgres. Duplicate submits return the
    existing row instead of inserting a second one (see ADR 0003).
    """

    __tablename__ = "actions"
    __mapper_args__: ClassVar[dict[str, Any]] = {"eager_defaults": True}
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "idempotency_key", name="uq_actions_tenant_idempotency_key"
        ),
        CheckConstraint(f"state IN ({states_sql_list()})", name="state_valid"),
        CheckConstraint(
            "policy_mode IS NULL OR policy_mode IN "
            f"({policy_modes_sql_list()})",
            name="policy_mode_valid",
        ),
        Index("ix_actions_tenant_state_created", "tenant_id", "state", "created_at"),
        Index("ix_actions_tenant_created", "tenant_id", "created_at"),
        Index("ix_actions_run_created", "run_id", "created_at"),
        # Cross-tenant worker queries for standalone actions (ADR 0006). Both are partial so
        # run-step actions never enter the index.
        Index(
            "ix_actions_standalone_claim",
            "created_at",
            "id",
            postgresql_where=text("run_id IS NULL AND state = 'approved'"),
        ),
        Index(
            "ix_actions_standalone_lease",
            "lease_expires_at",
            postgresql_where=text("run_id IS NULL AND state = 'running'"),
        ),
        Index(
            "uq_actions_run_step",
            "run_id",
            "step_index",
            unique=True,
            postgresql_where=text(
                "run_id IS NOT NULL AND step_index IS NOT NULL"
            ),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("runs.id", ondelete="RESTRICT"), nullable=True
    )
    step_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    locked_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    tool: Mapped[str] = mapped_column(String(200), nullable=False)
    args: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    args_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    state: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=ActionState.PENDING.value
    )
    policy_mode: Mapped[str | None] = mapped_column(String(20), nullable=True)
    policy_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
