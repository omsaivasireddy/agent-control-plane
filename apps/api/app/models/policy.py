import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.policy import DEFAULT_POLICY_MODE, policy_modes_sql_list


class Policy(Base):
    """Per-tool rule for one tenant. ``tool='*'`` is the tenant default."""

    __tablename__ = "policies"
    __table_args__ = (
        UniqueConstraint("tenant_id", "tool", name="uq_policies_tenant_tool"),
        CheckConstraint(f"mode IN ({policy_modes_sql_list()})", name="mode_valid"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    tool: Mapped[str] = mapped_column(String(200), nullable=False)
    mode: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=DEFAULT_POLICY_MODE.value
    )
    max_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    rules_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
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
