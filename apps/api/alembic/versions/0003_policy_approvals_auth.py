"""policy engine, approvals and API keys

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-02
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

# Hardcoded on purpose: migrations must not import application enums.
ROLES = ("agent", "approver", "admin", "viewer")
POLICY_MODES = ("auto_approve", "require_approval", "block")
DECISIONS = ("approved", "rejected")

ROLE_LIST = ", ".join(f"'{value}'" for value in ROLES)
POLICY_MODE_LIST = ", ".join(f"'{value}'" for value in POLICY_MODES)
DECISION_LIST = ", ".join(f"'{value}'" for value in DECISIONS)


def upgrade() -> None:
    op.create_table(
        "api_keys",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("key_hash", sa.String(length=64), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(f"role IN ({ROLE_LIST})", name="role_valid"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_api_keys_tenant_id_tenants",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_api_keys"),
        sa.UniqueConstraint("key_hash", name="uq_api_keys_key_hash"),
    )
    op.create_index("ix_api_keys_tenant_id", "api_keys", ["tenant_id"])

    op.create_table(
        "policies",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("tool", sa.String(length=200), nullable=False),
        sa.Column(
            "mode",
            sa.String(length=20),
            server_default=sa.text("'require_approval'"),
            nullable=False,
        ),
        sa.Column("max_amount", sa.Numeric(precision=18, scale=2), nullable=True),
        sa.Column(
            "rules_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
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
        sa.CheckConstraint(f"mode IN ({POLICY_MODE_LIST})", name="mode_valid"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_policies_tenant_id_tenants",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_policies"),
        sa.UniqueConstraint("tenant_id", "tool", name="uq_policies_tenant_tool"),
    )

    op.create_table(
        "approvals",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("action_id", sa.Uuid(), nullable=False),
        sa.Column("args_digest", sa.String(length=64), nullable=False),
        sa.Column("decided_by", sa.String(length=100), nullable=False),
        sa.Column("decision", sa.String(length=20), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column(
            "at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            f"decision IN ({DECISION_LIST})", name="decision_valid"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_approvals_tenant_id_tenants",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["action_id"],
            ["actions.id"],
            name="fk_approvals_action_id_actions",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_approvals"),
        sa.UniqueConstraint("action_id", name="uq_approvals_action_id"),
    )
    op.create_index("ix_approvals_tenant_at", "approvals", ["tenant_id", "at"])

    op.add_column("actions", sa.Column("policy_mode", sa.String(length=20), nullable=True))
    op.add_column("actions", sa.Column("policy_reason", sa.Text(), nullable=True))
    op.create_check_constraint(
        "policy_mode_valid",
        "actions",
        f"policy_mode IS NULL OR policy_mode IN ({POLICY_MODE_LIST})",
    )


def downgrade() -> None:
    # Explicit SQL: Alembic would re-apply the naming convention to the drop name.
    op.execute("ALTER TABLE actions DROP CONSTRAINT ck_actions_policy_mode_valid")
    op.drop_column("actions", "policy_reason")
    op.drop_column("actions", "policy_mode")

    op.drop_index("ix_approvals_tenant_at", table_name="approvals")
    op.drop_table("approvals")
    op.drop_table("policies")
    op.drop_index("ix_api_keys_tenant_id", table_name="api_keys")
    op.drop_table("api_keys")
