"""Rolling conversation summaries.

Summarisation is a *platform* concern, not a runtime one. A long conversation
must cost a bounded amount of context, and that guarantee cannot depend on
whether an agent runtime is reachable, how it happens to be configured, or what
it decides to write - so this module compacts a thread deterministically, with
no model call at all.

The result is extractive rather than abstractive: it keeps the newest entries
verbatim and states how many older ones it stands for. That is less elegant than
a generated paragraph and considerably more honest, because nothing in the
summary was invented. When an agent wants a written recap it can still store one
as a `summary` memory; this is the floor, not the ceiling.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

ELISION = "…"
OLDER_ENTRIES_TEMPLATE = "[{count} earlier entr{suffix} folded into this summary]"


@dataclass(frozen=True, slots=True)
class SummaryUpdate:
    """A recomputed summary and how much of the thread it now covers."""

    summary: str
    folded: int
    """Entries folded in by this pass."""


def fold(
    previous: str,
    entries: Sequence[str],
    *,
    max_chars: int,
    previously_folded: int = 0,
) -> SummaryUpdate:
    """Fold new entries into an existing summary, within a character budget.

    Newest content is kept and oldest content is dropped, because the newest is
    what the next turn is most likely to need. Whatever is dropped is replaced
    by a count, so the summary never silently loses history - it says how much
    it is standing in for.
    """
    cleaned = [entry.strip() for entry in entries if entry and entry.strip()]
    if not cleaned:
        return SummaryUpdate(summary=previous, folded=0)

    carried = _carried_lines(previous)
    lines = carried + cleaned

    kept: list[str] = []
    used = 0
    # Walk from the newest backwards so truncation drops the oldest.
    for line in reversed(lines):
        bounded = _bounded(line, max_chars)
        cost = len(bounded) + 1
        if used + cost > max_chars:
            break
        kept.append(bounded)
        used += cost
    kept.reverse()

    dropped = len(lines) - len(kept)
    total_dropped = previously_folded + dropped
    if total_dropped > 0:
        header = OLDER_ENTRIES_TEMPLATE.format(
            count=total_dropped, suffix="y" if total_dropped == 1 else "ies"
        )
        kept.insert(0, header)

    return SummaryUpdate(summary="\n".join(kept), folded=len(cleaned))


def _carried_lines(previous: str) -> list[str]:
    """The previous summary's content lines, without its fold marker."""
    if not previous.strip():
        return []
    return [line for line in previous.splitlines() if line.strip() and not line.startswith("[")]


def _bounded(line: str, max_chars: int) -> str:
    """Keep one entry from consuming the whole budget on its own."""
    ceiling = max(16, max_chars // 4)
    if len(line) <= ceiling:
        return line
    return line[: ceiling - len(ELISION)] + ELISION


def dropped_count(summary: str) -> int:
    """How many entries a summary says it stands in for. 0 when it says none."""
    for line in summary.splitlines():
        if line.startswith("[") and "folded into this summary" in line:
            digits = "".join(character for character in line if character.isdigit())
            return int(digits) if digits else 0
    return 0


__all__ = ["ELISION", "OLDER_ENTRIES_TEMPLATE", "SummaryUpdate", "dropped_count", "fold"]
