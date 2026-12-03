"""durable runs, run events and step checkpoints

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-02
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

# Hardcoded on purpose: migrations must not import application enums.
RUN_STATES = (
    "pending",
    "running",
    "waiting_approval",
    "succeeded",
    "failed",
    "blocked",
    "canceled",
    "unknown",
)
RUN_STATE_LIST = ", ".join(f"'{value}'" for value in RUN_STATES)

# sha256 of the canonical empty plan, used to backfill runs that predate this migration.
LEGACY_PLAN_DIGEST = "4430e7786edc0f8419f02e909c15422ebf572287a58132d8f6f33250ce053121"


def upgrade() -> None:
    op.add_column(
        "runs",
        sa.Column(
            "plan_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column("runs", sa.Column("plan_digest", sa.String(length=64), nullable=True))
    op.add_column(
        "runs", sa.Column("total_steps", sa.Integer(), server_default=sa.text("0"), nullable=False)
    )
    op.add_column(
        "runs", sa.Column("idempotency_key", sa.String(length=200), nullable=True)
    )
    op.add_column(
        "runs", sa.Column("next_step", sa.Integer(), server_default=sa.text("0"), nullable=False)
    )
    op.add_column("runs", sa.Column("locked_by", sa.String(length=100), nullable=True))
    op.add_column(
        "runs", sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "runs", sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False)
    )
    op.add_column("runs", sa.Column("error", sa.Text(), nullable=True))

    # Legacy rows could not be created through the API; give them a key and a digest so the
    # new constraints can be added without deleting history.
    op.execute(
        "UPDATE runs SET idempotency_key = 'legacy-' || id::text "
        "WHERE idempotency_key IS NULL"
    )
    op.execute(
        f"UPDATE runs SET plan_digest = '{LEGACY_PLAN_DIGEST}' "
        "WHERE plan_digest IS NULL"
    )
    op.execute(
        f"UPDATE runs SET status = 'unknown' WHERE status NOT IN ({RUN_STATE_LIST})"
    )

    op.alter_column("runs", "idempotency_key", nullable=False)
    op.alter_column("runs", "plan_digest", nullable=False)
    op.create_unique_constraint(
        "uq_runs_tenant_idempotency_key", "runs", ["tenant_id", "idempotency_key"]
    )
    op.create_check_constraint("status_valid", "runs", f"status IN ({RUN_STATE_LIST})")
    op.create_index("ix_runs_status_created", "runs", ["status", "created_at"])

    op.create_table(
        "run_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("from_state", sa.String(length=20), nullable=True),
        sa.Column("to_state", sa.String(length=20), nullable=False),
        sa.Column("actor", sa.String(length=100), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column(
            "at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(f"to_state IN ({RUN_STATE_LIST})", name="to_state_valid"),
        sa.CheckConstraint(
            f"from_state IS NULL OR from_state IN ({RUN_STATE_LIST})",
            name="from_state_valid",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["runs.id"],
            name="fk_run_events_run_id_runs",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_run_events"),
    )
    op.create_index("ix_run_events_run_id_id", "run_events", ["run_id", "id"])

    op.add_column("actions", sa.Column("step_index", sa.Integer(), nullable=True))
    op.create_index(
        "uq_actions_run_step",
        "actions",
        ["run_id", "step_index"],
        unique=True,
        postgresql_where=sa.text("run_id IS NOT NULL AND step_index IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_actions_run_step", table_name="actions")
    op.drop_column("actions", "step_index")

    op.drop_index("ix_run_events_run_id_id", table_name="run_events")
    op.drop_table("run_events")

    op.drop_index("ix_runs_status_created", table_name="runs")
    # Explicit SQL: Alembic would re-apply the naming convention to the drop names.
    op.execute("ALTER TABLE runs DROP CONSTRAINT ck_runs_status_valid")
    op.execute("ALTER TABLE runs DROP CONSTRAINT uq_runs_tenant_idempotency_key")

    for column in (
        "error",
        "attempts",
        "lease_expires_at",
        "locked_by",
        "next_step",
        "idempotency_key",
        "total_steps",
        "plan_digest",
        "plan_json",
    ):
        op.drop_column("runs", column)
