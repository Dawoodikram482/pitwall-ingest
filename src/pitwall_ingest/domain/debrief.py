"""Race debriefs (PW-19): one per race, written by the agent, stored here as a draft.

The ingest service owns the database, so it keeps the debriefs; the agent only writes the
text. A debrief goes through three states:

- ``writing``: claimed by the workflow; the agent is writing it.
- ``draft``: written, waiting for a person to review it (PW-20 adds review).
- ``failed``: the agent could not write it; the error is kept, and the next request retries.

Claiming is what makes it one per race: a race that already has a draft, or a debrief
being written right now, is not written again unless asked to (``force``). A ``writing``
claim older than ``STALE_AFTER`` counts as abandoned (the workflow or the agent stopped
halfway) and can be claimed again.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

Status = Literal["writing", "draft", "failed"]

STALE_AFTER = timedelta(minutes=30)
"""A debrief still writing after this long is taken as abandoned."""


@dataclass(frozen=True)
class RaceRef:
    """The race a debrief is about."""

    session_key: int
    meeting_key: int | None
    meeting_name: str
    year: int

    @property
    def title(self) -> str:
        """e.g. 2026 Qatar Grand Prix."""
        return f"{self.year} {self.meeting_name}"


@dataclass(frozen=True)
class Debrief:
    """A stored debrief and where it stands."""

    race: RaceRef
    status: Status
    attempts: int
    created_at: datetime
    updated_at: datetime
    title: str | None = None
    markdown: str | None = None
    grounded: bool | None = None
    details: dict[str, Any] | None = None
    """What the agent reported about how it was written (sections, checks, cost)."""
    error: str | None = None
    written_at: datetime | None = None


def may_claim(existing: Debrief | None, now: datetime, *, force: bool = False) -> bool:
    """True if a new attempt at writing this race's debrief should start now."""
    if existing is None or force or existing.status == "failed":
        return True
    if existing.status == "writing":
        return now - existing.updated_at > STALE_AFTER
    return False
