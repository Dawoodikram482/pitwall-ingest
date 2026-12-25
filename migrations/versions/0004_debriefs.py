"""Race debriefs (PW-19): one row per race, written by the agent, kept as a draft.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-24

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create debriefs."""
    op.create_table(
        "debriefs",
        sa.Column("session_key", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("meeting_key", sa.Integer(), nullable=True),
        sa.Column("meeting_name", sa.Text(), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("markdown", sa.Text(), nullable=True),
        sa.Column("grounded", sa.Boolean(), nullable=True),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("written_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("status IN ('writing', 'draft', 'failed')", name=op.f("ck_debriefs_status")),
        sa.CheckConstraint("attempts >= 1", name=op.f("ck_debriefs_attempts_positive")),
        sa.PrimaryKeyConstraint("session_key", name=op.f("pk_debriefs")),
    )
    op.create_index(op.f("ix_debriefs_year"), "debriefs", ["year"], unique=False)


def downgrade() -> None:
    """Drop debriefs."""
    op.drop_index(op.f("ix_debriefs_year"), table_name="debriefs")
    op.drop_table("debriefs")
