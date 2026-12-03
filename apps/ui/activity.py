"""One feed for a record card: what people wrote and what changed, by day.

A card merges its notes (comments, written by people) with its change
history (``apps.ui.history``), newest first. Runs of the same change made at
once by one person to records of one kind — opening a month creates a dozen
lessons — become one line with a count, so the people's notes stay visible.
"""

from __future__ import annotations

import datetime
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from django.utils import timezone

from .history import HistoryEntry

#: Changes this close together, by one person, of one kind, form one line.
BATCH_WINDOW = datetime.timedelta(minutes=2)


@dataclass(frozen=True)
class Note:
    """Something a person wrote on the card (a comment)."""

    at: datetime.datetime
    author: Any
    payload: Any  # what the card's template renders (e.g. a comment feed item)


@dataclass
class ActivityItem:
    at: datetime.datetime
    kind: str  # "note" or "change"
    actor: Any = None
    note: Note | None = None
    entries: list[HistoryEntry] = field(default_factory=list)

    @property
    def entry(self) -> HistoryEntry | None:
        return self.entries[0] if self.entries else None

    @property
    def count(self) -> int:
        return len(self.entries)


@dataclass(frozen=True)
class ActivityDay:
    date: datetime.date
    items: tuple[ActivityItem, ...]


def _same_batch(item: ActivityItem, entry: HistoryEntry) -> bool:
    first = item.entry
    return (
        item.kind == "change"
        and first is not None
        and first.model_label == entry.model_label
        and first.action == entry.action
        and getattr(first.actor, "pk", None) == getattr(entry.actor, "pk", None)
        and abs(item.at - entry.at) <= BATCH_WINDOW
    )


def build_activity(
    notes: Iterable[Note],
    history: Sequence[HistoryEntry],
    *,
    hidden_kinds: Iterable[str] = (),
) -> list[ActivityDay]:
    """Notes and changes newest first, grouped by local day.

    ``hidden_kinds``: model labels whose changes the feed leaves out because
    it shows them otherwise (the comments themselves).
    """
    hidden = {str(kind) for kind in hidden_kinds}
    items = [ActivityItem(at=note.at, kind="note", actor=note.author, note=note) for note in notes]
    changes: list[ActivityItem] = []
    for entry in sorted(history, key=lambda e: e.at, reverse=True):
        if entry.model_label in hidden:
            continue
        if changes and _same_batch(changes[-1], entry):
            changes[-1].entries.append(entry)
            continue
        changes.append(ActivityItem(at=entry.at, kind="change", actor=entry.actor, entries=[entry]))
    items.extend(changes)
    items.sort(key=lambda item: item.at, reverse=True)

    days: list[ActivityDay] = []
    tz = timezone.get_current_timezone()
    bucket: list[ActivityItem] = []
    current: datetime.date | None = None
    for item in items:
        day = timezone.localtime(item.at, tz).date()
        if current is not None and day != current:
            days.append(ActivityDay(date=current, items=tuple(bucket)))
            bucket = []
        current = day
        bucket.append(item)
    if current is not None:
        days.append(ActivityDay(date=current, items=tuple(bucket)))
    return days
