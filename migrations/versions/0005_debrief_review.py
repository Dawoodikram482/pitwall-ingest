"""Debrief review (PW-20): the approved state, the agent's own text, who approved and when.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-30

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the review columns; existing drafts keep their text as the agent's own."""
    op.add_column("debriefs", sa.Column("agent_markdown", sa.Text(), nullable=True))
    op.add_column("debriefs", sa.Column("edited_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("debriefs", sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("debriefs", sa.Column("approved_by", sa.Text(), nullable=True))
    op.execute("UPDATE debriefs SET agent_markdown = markdown WHERE markdown IS NOT NULL")
    op.drop_constraint(op.f("ck_debriefs_status"), "debriefs", type_="check")
    op.create_check_constraint(
        op.f("ck_debriefs_status"), "debriefs", "status IN ('writing', 'draft', 'approved', 'failed')"
    )


def downgrade() -> None:
    """Drop the review columns; an approved debrief becomes a draft again."""
    op.execute("UPDATE debriefs SET status = 'draft' WHERE status = 'approved'")
    op.drop_constraint(op.f("ck_debriefs_status"), "debriefs", type_="check")
    op.create_check_constraint(
        op.f("ck_debriefs_status"), "debriefs", "status IN ('writing', 'draft', 'failed')"
    )
    op.drop_column("debriefs", "approved_by")
    op.drop_column("debriefs", "approved_at")
    op.drop_column("debriefs", "edited_at")
    op.drop_column("debriefs", "agent_markdown")
