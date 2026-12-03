"""llm gateway usage and standalone action leases

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Standalone actions are claimed by the worker through a lease (ADR 0006).
    op.add_column("actions", sa.Column("locked_by", sa.String(length=100), nullable=True))
    op.add_column(
        "actions",
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_actions_standalone_claim",
        "actions",
        ["created_at", "id"],
        postgresql_where=sa.text("run_id IS NULL AND state = 'approved'"),
    )
    op.create_index(
        "ix_actions_standalone_lease",
        "actions",
        ["lease_expires_at"],
        postgresql_where=sa.text("run_id IS NULL AND state = 'running'"),
    )

    op.create_table(
        "gateway_calls",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("action_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("provider", sa.String(length=100), nullable=False),
        sa.Column("model", sa.String(length=200), nullable=False),
        sa.Column(
            "input_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "output_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column("cost_micros", sa.BigInteger(), nullable=True),
        sa.Column(
            "saved_cost_micros",
            sa.BigInteger(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "cached", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column(
            "attempts", sa.Integer(), server_default=sa.text("1"), nullable=False
        ),
        sa.Column(
            "latency_ms", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "input_tokens >= 0", name="input_tokens_non_negative"
        ),
        sa.CheckConstraint(
            "output_tokens >= 0", name="output_tokens_non_negative"
        ),
        sa.CheckConstraint(
            "cost_micros IS NULL OR cost_micros >= 0", name="cost_non_negative"
        ),
        sa.CheckConstraint(
            "saved_cost_micros >= 0", name="saved_cost_non_negative"
        ),
        sa.CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        sa.CheckConstraint("latency_ms >= 0", name="latency_non_negative"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_gateway_calls_tenant_id_tenants",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["action_id"],
            ["actions.id"],
            name="fk_gateway_calls_action_id_actions",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["runs.id"],
            name="fk_gateway_calls_run_id_runs",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_gateway_calls"),
        sa.UniqueConstraint("action_id", name="uq_gateway_calls_action_id"),
    )
    op.create_index(
        "ix_gateway_calls_tenant_at", "gateway_calls", ["tenant_id", "at"]
    )


def downgrade() -> None:
    op.drop_index("ix_gateway_calls_tenant_at", table_name="gateway_calls")
    op.drop_table("gateway_calls")

    op.drop_index("ix_actions_standalone_lease", table_name="actions")
    op.drop_index("ix_actions_standalone_claim", table_name="actions")
    op.drop_column("actions", "lease_expires_at")
    op.drop_column("actions", "locked_by")
