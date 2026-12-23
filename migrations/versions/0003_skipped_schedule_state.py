"""Scheduled loads can be skipped: history and session types that are not scheduled.

Adds the ``skipped`` state, then fixes schedules written by 0.7.0, which planned every past
session of the season as if it had just ended: waiting practice and testing sessions become
``skipped`` (``not_scheduled``), and waiting sessions that ended more than three days ago
become ``skipped`` (``missed``), even if 0.7.0 already tried them, so they stop retrying and
cannot raise alerts. 0.7.0 ran for a day, so no waiting row that old was a real, recent
session. Loaded and given-up sessions keep their state.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-23

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEDULED = ("Race", "Qualifying", "Sprint", "Sprint Qualifying")


def upgrade() -> None:
    """Allow skipped, and skip what 0.7.0 should not have planned."""
    op.drop_constraint(op.f("ck_scheduled_loads_state"), "scheduled_loads", type_="check")
    op.create_check_constraint(
        op.f("ck_scheduled_loads_state"),
        "scheduled_loads",
        "state IN ('waiting', 'done', 'gave_up', 'skipped')",
    )
    op.execute(
        sa.text(
            "UPDATE scheduled_loads SET state = 'skipped', last_status = 'not_scheduled', "
            "next_attempt_at = NULL, updated_at = now() "
            "WHERE state = 'waiting' AND session_name NOT IN :names"
        ).bindparams(sa.bindparam("names", SCHEDULED, expanding=True))
    )
    op.execute(
        "UPDATE scheduled_loads SET state = 'skipped', last_status = 'missed', next_attempt_at = NULL, "
        "updated_at = now() WHERE state = 'waiting' AND date_end < now() - interval '3 days'"
    )


def downgrade() -> None:
    """Skipped sessions become done again, then the state is removed."""
    op.execute("UPDATE scheduled_loads SET state = 'done' WHERE state = 'skipped'")
    op.drop_constraint(op.f("ck_scheduled_loads_state"), "scheduled_loads", type_="check")
    op.create_check_constraint(
        op.f("ck_scheduled_loads_state"), "scheduled_loads", "state IN ('waiting', 'done', 'gave_up')"
    )
