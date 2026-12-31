"""Publish reviewed debriefs as Markdown files (PW-30), for the repo's docs.

``pitwall-ingest debrief export --year 2026 --out docs/debriefs/2026`` writes one file per
approved debrief, named by race date and name, and a ``README.md`` index. Only approved
debriefs are published by default: approval is the record that a person read this exact
text (PW-20). The agent's "draft" line is replaced by who approved it and when, and an
edited debrief says so, because the grounding check covered the agent's text, not the edits.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from pitwall_ingest.domain.debrief import Debrief, Status
from pitwall_ingest.domain.schedule import CalendarEntry

DRAFT_LINE = re.compile(
    r"^_Draft written by Pit Wall on (\d{4}-\d{2}-\d{2}) from race session (\d+)\. .*_$", re.M
)


@dataclass(frozen=True)
class Exported:
    """One written file."""

    path: Path
    debrief: Debrief


def slug(name: str) -> str:
    """``São Paulo Grand Prix`` -> ``sao-paulo-grand-prix``."""
    plain = name.casefold().translate(str.maketrans("ãáàâäéèêëíìîïóòôöõúùûüçñ", "aaaaaeeeeiiiiooooouuuucn"))
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-")


def published(debrief: Debrief) -> str:
    """The debrief's text with the draft line replaced by its review record."""
    text = (debrief.markdown or "").rstrip("\n") + "\n"
    if debrief.status != "approved":
        return text
    who = debrief.approved_by or "a reviewer"
    when = debrief.approved_at.date().isoformat() if debrief.approved_at else "an unknown date"
    edited = (
        " A person edited it before approving: the check covered the agent's text, not the edits."
        if debrief.edited
        else ""
    )

    def review(match: re.Match[str]) -> str:
        return (
            f"_Written by Pit Wall on {match[1]} from race session {match[2]}, reviewed and approved by "
            f"{who} on {when}. Every number in the agent's text was checked against the race data, "
            f"except where a section says otherwise.{edited}_"
        )

    return DRAFT_LINE.sub(review, text, count=1)


def export(
    debriefs: Sequence[Debrief],
    races: Sequence[CalendarEntry],
    out: Path,
    *,
    statuses: Sequence[Status] = ("approved",),
) -> list[Exported]:
    """Write the debriefs in ``statuses`` to ``out``, plus an index; returns what was written."""
    dates = {race.session_key: race.date_start for race in races}
    chosen = sorted(
        (d for d in debriefs if d.status in statuses and d.markdown),
        key=lambda d: (
            dates.get(d.race.session_key) is None,
            dates.get(d.race.session_key),
            d.race.meeting_name,
        ),
    )
    out.mkdir(parents=True, exist_ok=True)
    written: list[Exported] = []
    for debrief in chosen:
        day = dates.get(debrief.race.session_key)
        prefix = f"{day.date().isoformat()}-" if day else ""
        path = out / f"{prefix}{slug(debrief.race.meeting_name)}.md"
        path.write_text(published(debrief), encoding="utf-8")
        written.append(Exported(path, debrief))
    (out / "README.md").write_text(_index(written, debriefs, statuses), encoding="utf-8")
    return written


def _index(written: Sequence[Exported], debriefs: Sequence[Debrief], statuses: Sequence[Status]) -> str:
    year = written[0].debrief.race.year if written else (debriefs[0].race.year if debriefs else "")
    lines = [
        f"# {year} race debriefs",
        "",
        "Written by the Pit Wall agent after each race from the race data, every number checked "
        "against that data, and reviewed by a person before publishing "
        "([how](https://github.com/Dawoodikram482/pitwall-ingest/blob/main/docs/debriefs.md)).",
        "",
        "| Race | Status | Numbers checked | Edited by a person |",
        "| --- | --- | --- | --- |",
    ]
    for item in written:
        d = item.debrief
        checked = "yes" if d.grounded else "some flagged"
        edited = "yes" if d.edited else "no"
        lines.append(f"| [{d.race.meeting_name}]({item.path.name}) | {d.status} | {checked} | {edited} |")
    left_out = [d for d in debriefs if d.status not in statuses]
    if left_out:
        names = ", ".join(f"{d.race.meeting_name} ({d.status})" for d in left_out)
        lines += ["", f"Not published yet: {names}."]
    return "\n".join(lines) + "\n"
