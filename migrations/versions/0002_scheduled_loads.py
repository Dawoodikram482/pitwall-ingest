"""The post-session load schedule (PW-9): one row per calendar session.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-22

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create scheduled_loads."""
    op.create_table(
        "scheduled_loads",
        sa.Column("session_key", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("meeting_key", sa.Integer(), nullable=False),
        sa.Column("meeting_name", sa.Text(), nullable=False),
        sa.Column("session_name", sa.Text(), nullable=False),
        sa.Column("session_type", sa.Text(), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("date_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("date_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_run_id", sa.BigInteger(), nullable=True),
        sa.Column("last_status", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("state IN ('waiting', 'done', 'gave_up')", name=op.f("ck_scheduled_loads_state")),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_scheduled_loads_attempts_not_negative")),
        sa.PrimaryKeyConstraint("session_key", name=op.f("pk_scheduled_loads")),
    )
    op.create_index(
        op.f("ix_scheduled_loads_state_next_attempt_at"),
        "scheduled_loads",
        ["state", "next_attempt_at"],
        unique=False,
    )
    op.create_index(op.f("ix_scheduled_loads_year"), "scheduled_loads", ["year"], unique=False)


def downgrade() -> None:
    """Drop scheduled_loads."""
    op.drop_index(op.f("ix_scheduled_loads_year"), table_name="scheduled_loads")
    op.drop_index(op.f("ix_scheduled_loads_state_next_attempt_at"), table_name="scheduled_loads")
    op.drop_table("scheduled_loads")
