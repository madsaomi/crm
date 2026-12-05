"""A group's days of the week, stored as a 7-bit mask (Monday = bit 0 … Sunday = bit 6).

Why a bitmask: the set is tiny and fixed, and the overlap check needs "do two
sets share a day?" in the database. ``F("weekdays").bitand(mask)`` answers it
on SQLite (tests) and PostgreSQL alike, which an ``ArrayField`` (Postgres
only) or a join table (a query per group, harder to compare) would not; the
column stays one small integer with a ``CHECK`` of 1..127.

The centre's two usual patterns have names of their own: MWF (Mon/Wed/Fri)
and TTS (Tue/Thu/Sat), as in the old timetable.
"""

from __future__ import annotations

import datetime
from collections.abc import Iterable
from enum import IntEnum

from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy


class Weekday(IntEnum):
    MONDAY = 0
    TUESDAY = 1
    WEDNESDAY = 2
    THURSDAY = 3
    FRIDAY = 4
    SATURDAY = 5
    SUNDAY = 6

    @property
    def abbreviation(self) -> str:
        return str(_ABBREVIATIONS[self])


_ABBREVIATIONS = (
    pgettext_lazy("weekday", "Mon"),
    pgettext_lazy("weekday", "Tue"),
    pgettext_lazy("weekday", "Wed"),
    pgettext_lazy("weekday", "Thu"),
    pgettext_lazy("weekday", "Fri"),
    pgettext_lazy("weekday", "Sat"),
    pgettext_lazy("weekday", "Sun"),
)

ALL_DAYS = 0b1111111


def to_mask(days: Iterable[int]) -> int:
    """``to_mask([Weekday.MONDAY, Weekday.WEDNESDAY])`` → ``0b101``."""
    mask = 0
    for day in days:
        mask |= 1 << Weekday(int(day))
    return mask


def from_mask(mask: int) -> list[Weekday]:
    return [day for day in Weekday if mask & (1 << day)]


MWF = to_mask([Weekday.MONDAY, Weekday.WEDNESDAY, Weekday.FRIDAY])
TTS = to_mask([Weekday.TUESDAY, Weekday.THURSDAY, Weekday.SATURDAY])


class DaysPattern(models.TextChoices):
    """The quick picks of the group form and the "days" filter of the list."""

    MWF = "mwf", "MWF"
    TTS = "tts", "TTS"
    OTHER = "other", _("Other days")

    @property
    def mask(self) -> int | None:
        """The days of a named pattern; ``None`` for "other"."""
        return {DaysPattern.MWF: MWF, DaysPattern.TTS: TTS}.get(self)


def pattern_of(mask: int) -> DaysPattern:
    return {MWF: DaysPattern.MWF, TTS: DaysPattern.TTS}.get(mask, DaysPattern.OTHER)


def days_label(mask: int) -> str:
    """``MWF`` / ``TTS`` for the named patterns, else ``Mon/Sun`` abbreviations."""
    pattern = pattern_of(mask)
    if pattern is not DaysPattern.OTHER:
        return pattern.label
    return "/".join(day.abbreviation for day in from_mask(mask))


def pattern_condition(pattern: str, field: str = "weekdays") -> Q:
    """Rows whose days match ``pattern`` (for the list filter)."""
    named = DaysPattern(pattern).mask
    if named is not None:
        return Q(**{field: named})
    return ~Q(**{f"{field}__in": [MWF, TTS]})


def day_choices() -> list[tuple[int, str]]:
    return [(day.value, day.abbreviation) for day in Weekday]


def weekday_date(day: datetime.date) -> str:
    """``Wed 12.11``: a date as the timetable heads name it."""
    return f"{Weekday(day.weekday()).abbreviation} {day:%d.%m}"
