"""budgets and limits

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "budgets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("scope", sa.String(length=10), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("limit_micros", sa.BigInteger(), nullable=True),
        sa.Column("limit_actions", sa.Integer(), nullable=True),
        sa.Column(
            "spent_micros",
            sa.BigInteger(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "spent_actions",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("scope IN ('tenant', 'run')", name="scope_valid"),
        sa.CheckConstraint(
            "(scope = 'tenant' AND run_id IS NULL) "
            "OR (scope = 'run' AND run_id IS NOT NULL)",
            name="scope_run_match",
        ),
        sa.CheckConstraint(
            "limit_micros IS NULL OR limit_micros >= 0",
            name="limit_micros_non_negative",
        ),
        sa.CheckConstraint(
            "limit_actions IS NULL OR limit_actions >= 0",
            name="limit_actions_non_negative",
        ),
        sa.CheckConstraint("spent_micros >= 0", name="spent_micros_non_negative"),
        sa.CheckConstraint("spent_actions >= 0", name="spent_actions_non_negative"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_budgets_tenant_id_tenants",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["runs.id"],
            name="fk_budgets_run_id_runs",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_budgets"),
    )
    op.create_index(
        "uq_budgets_tenant",
        "budgets",
        ["tenant_id"],
        unique=True,
        postgresql_where=sa.text("scope = 'tenant'"),
    )
    op.create_index(
        "uq_budgets_run",
        "budgets",
        ["run_id"],
        unique=True,
        postgresql_where=sa.text("scope = 'run'"),
    )
    op.create_index("ix_budgets_tenant_scope", "budgets", ["tenant_id", "scope"])

    # Existing tenants get an unlimited budget row so spend tracking starts from zero.
    op.execute(
        """
        INSERT INTO budgets
            (id, tenant_id, scope, limit_micros, limit_actions, spent_micros, spent_actions)
        SELECT gen_random_uuid(), id, 'tenant', NULL, NULL, 0, 0
        FROM tenants
        """
    )


def downgrade() -> None:
    op.drop_index("ix_budgets_tenant_scope", table_name="budgets")
    op.drop_index("uq_budgets_run", table_name="budgets")
    op.drop_index("uq_budgets_tenant", table_name="budgets")
    op.drop_table("budgets")
