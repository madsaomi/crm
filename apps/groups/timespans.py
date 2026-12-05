"""Times of day as minutes after midnight, and whether two spans overlap.

Pure Python (no Django), so both the groups' overlap rules and the schedule
grid's placement maths use the same arithmetic.
"""

from __future__ import annotations

import datetime

MINUTES_PER_DAY = 24 * 60


def minutes_of(value: datetime.time) -> int:
    """``09:30`` → ``570``."""
    return value.hour * 60 + value.minute


def spans_overlap(start: int, end: int, other_start: int, other_end: int) -> bool:
    """Whether two half-open spans of minutes ``[start, end)`` share a moment."""
    return start < other_end and other_start < end


class TimeSpanMixin:
    """``start_minute`` / ``end_minute`` / ``end_time`` for a row with
    ``start_time`` and ``duration_minutes`` (a group, a catch-up)."""

    start_time: datetime.time
    duration_minutes: int

    @property
    def start_minute(self) -> int:
        """Minutes after midnight it starts."""
        return minutes_of(self.start_time)

    @property
    def end_minute(self) -> int:
        """Minutes after midnight it ends (1440 when it ends at midnight)."""
        return self.start_minute + self.duration_minutes

    @property
    def end_time(self) -> datetime.time:
        minutes = self.end_minute
        return datetime.time(minutes // 60 % 24, minutes % 60)
