"""run replay lineage

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # A run can be a replay of an earlier run. The lineage is stored on the replay row so a
    # replay is a normal run: same ledger, policy, approvals and worker path (ADR 0009).
    op.add_column("runs", sa.Column("source_run_id", sa.Uuid(), nullable=True))
    op.add_column(
        "runs",
        sa.Column(
            "replay_overrides",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )
    op.create_foreign_key(
        "fk_runs_source_run_id_runs",
        "runs",
        "runs",
        ["source_run_id"],
        ["id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint("fk_runs_source_run_id_runs", "runs", type_="foreignkey")
    op.drop_column("runs", "replay_overrides")
    op.drop_column("runs", "source_run_id")
