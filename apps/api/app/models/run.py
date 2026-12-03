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
from app.core.run_states import RunState, run_states_sql_list


class Run(Base):
    """A multi-step run, executed by the worker and checkpointed in Postgres.

    The plan is immutable JSONB. Progress is ``next_step``: it advances in the same
    transaction that records the step's action outcome, so a crash can neither replay a
    completed step nor skip an unstarted one.

    ``locked_by`` and ``lease_expires_at`` are the worker's ownership: a dead worker simply
    stops renewing, and the run becomes claimable again.
    """

    __tablename__ = "runs"
    __mapper_args__: ClassVar[dict[str, Any]] = {"eager_defaults": True}
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "idempotency_key", name="uq_runs_tenant_idempotency_key"
        ),
        CheckConstraint(f"status IN ({run_states_sql_list()})", name="status_valid"),
        Index("ix_runs_tenant_created", "tenant_id", "created_at"),
        Index("ix_runs_status_created", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=RunState.PENDING.value
    )
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    plan_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    plan_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    source_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("runs.id", ondelete="RESTRICT"), nullable=True
    )
    replay_overrides: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, nullable=True
    )
    total_steps: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    next_step: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    locked_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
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
