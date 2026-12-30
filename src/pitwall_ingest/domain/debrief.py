"""Race debriefs (PW-19): one per race, written by the agent, stored here as a draft.

The ingest service owns the database, so it keeps the debriefs; the agent only writes the
text. A debrief goes through four states:

- ``writing``: claimed by the workflow; the agent is writing it.
- ``draft``: written, waiting for a person to review it; the text can be edited.
- ``approved``: a person approved this exact text (PW-20); it is locked until reopened,
  which makes it a draft again.
- ``failed``: the agent could not write it; the error is kept, and the next request retries.

The agent's own text is kept as ``agent_markdown`` next to the current ``markdown``: the
grounding check passed on the agent's text, not on a person's edits, so an edited debrief
says so (``edited``), and the pairs are a record of where the agent needed correcting.

Claiming is what makes it one per race: a race that already has a draft, or a debrief
being written right now, is not written again unless asked to (``force``). A ``writing``
claim older than ``STALE_AFTER`` counts as abandoned (the workflow or the agent stopped
halfway) and can be claimed again.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

Status = Literal["writing", "draft", "approved", "failed"]
ReviewAction = Literal["edit", "approve", "reopen"]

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
    agent_markdown: str | None = None
    """The text exactly as the agent wrote it; ``markdown`` is the current, possibly edited text."""
    edited_at: datetime | None = None
    approved_at: datetime | None = None
    approved_by: str | None = None

    @property
    def edited(self) -> bool:
        """True when a person changed the agent's text: the grounding check does not cover it."""
        return self.agent_markdown is not None and self.markdown != self.agent_markdown


class ReviewError(ValueError):
    """The review step does not fit the debrief's state (e.g. editing an approved one)."""


def check_review(debrief: Debrief, action: ReviewAction) -> None:
    """Raise ReviewError unless ``action`` is allowed in the debrief's state.

    Only a draft can be edited or approved, and only an approved debrief reopened; a
    debrief being written, or one that failed, has no text to review yet.
    """
    allowed = "approved" if action == "reopen" else "draft"
    if debrief.status != allowed:
        raise ReviewError(f"cannot {action} a debrief that is {debrief.status}; only a {allowed} one")
    if action == "approve" and not debrief.markdown:
        raise ReviewError("cannot approve a debrief with no text")


def may_claim(existing: Debrief | None, now: datetime, *, force: bool = False) -> bool:
    """True if a new attempt at writing this race's debrief should start now."""
    if existing is None or force or existing.status == "failed":
        return True
    if existing.status == "writing":
        return now - existing.updated_at > STALE_AFTER
    return False
