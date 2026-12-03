import uuid
from datetime import datetime
from typing import ClassVar

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class Budget(Base):
    """A spend and action limit for one tenant or one run.

    Counters live on this row so a budget check is one indexed lookup plus one row lock, not an
    aggregate over the whole usage ledger. ``scope='tenant'`` has no ``run_id``; ``scope='run'``
    always has one. Partial unique indexes enforce one row per scope.
    """

    __tablename__ = "budgets"
    __mapper_args__: ClassVar[dict] = {"eager_defaults": True}
    __table_args__ = (
        CheckConstraint("scope IN ('tenant', 'run')", name="scope_valid"),
        CheckConstraint(
            "(scope = 'tenant' AND run_id IS NULL) "
            "OR (scope = 'run' AND run_id IS NOT NULL)",
            name="scope_run_match",
        ),
        CheckConstraint(
            "limit_micros IS NULL OR limit_micros >= 0",
            name="limit_micros_non_negative",
        ),
        CheckConstraint(
            "limit_actions IS NULL OR limit_actions >= 0",
            name="limit_actions_non_negative",
        ),
        CheckConstraint("spent_micros >= 0", name="spent_micros_non_negative"),
        CheckConstraint("spent_actions >= 0", name="spent_actions_non_negative"),
        Index(
            "uq_budgets_tenant",
            "tenant_id",
            unique=True,
            postgresql_where=text("scope = 'tenant'"),
        ),
        Index(
            "uq_budgets_run",
            "run_id",
            unique=True,
            postgresql_where=text("scope = 'run'"),
        ),
        Index("ix_budgets_tenant_scope", "tenant_id", "scope"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    scope: Mapped[str] = mapped_column(String(10), nullable=False)
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("runs.id", ondelete="RESTRICT"), nullable=True
    )
    limit_micros: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    limit_actions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    spent_micros: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("0")
    )
    spent_actions: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
