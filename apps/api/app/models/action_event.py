import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.states import states_sql_list


class ActionEvent(Base):
    """Append-only audit trail. Rows are never updated or deleted."""

    __tablename__ = "action_events"
    __table_args__ = (
        CheckConstraint(f"to_state IN ({states_sql_list()})", name="to_state_valid"),
        CheckConstraint(
            f"from_state IS NULL OR from_state IN ({states_sql_list()})",
            name="from_state_valid",
        ),
        Index("ix_action_events_action_id_id", "action_id", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    action_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("actions.id", ondelete="RESTRICT"), nullable=False
    )
    from_state: Mapped[str | None] = mapped_column(String(20), nullable=True)
    to_state: Mapped[str] = mapped_column(String(20), nullable=False)
    actor: Mapped[str] = mapped_column(String(100), nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
