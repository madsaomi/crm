"""What the schedule grid shows, read from and written back to GET parameters.

Everything the reader picks — branch, date, day mode, days, layout, "only
my groups" — is a query parameter, so a grid can be shared as a link.
``ScheduleSelection.from_query`` falls back to a default for every missing or
malformed value instead of failing; ``query(**changes)`` builds the link to
the same grid with some choices changed (the tabs, arrows and switches).

Pure Python: no database, no request.
"""

from __future__ import annotations

import datetime
from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from enum import StrEnum
from urllib.parse import urlencode

from django.utils.translation import gettext

from apps.groups.weekdays import DaysPattern, Weekday, from_mask

from .grid import Layout

ONE_DAY = datetime.timedelta(days=1)
ONE_WEEK = datetime.timedelta(days=7)
DAY_SETS = (DaysPattern.MWF, DaysPattern.TTS)


class DayMode(StrEnum):
    """Both sets (MWF above TTS, as on the centre's sheet), one set, or one weekday."""

    WEEK = "week"
    SET = "set"
    DAY = "day"


@dataclass(frozen=True)
class Tab:
    label: str
    query: str
    is_current: bool
    title: str = ""  # tooltip: the days behind MWF / TTS


@dataclass(frozen=True)
class ScheduleSelection:
    branch_id: int | None
    date: datetime.date
    mode: DayMode
    day_set: DaysPattern
    layout: Layout
    only_mine: bool = False

    # --- reading and writing the query -------------------------------------

    @classmethod
    def from_query(
        cls,
        query: Mapping[str, str],
        *,
        today: datetime.date,
        branch_ids: Collection[int],
        default_branch_id: int | None,
        default_layout: Layout = Layout.ROOMS_AS_COLUMNS,
        offers_only_mine: bool = False,
    ) -> ScheduleSelection:
        """The selection a query asks for; any bad or missing value falls back.

        ``branch_ids`` are the branches that may be picked; ``offers_only_mine``
        says whether ``mine=1`` is honoured (teachers only).
        """
        date = _parse_date(query.get("date")) or today
        return cls(
            branch_id=_parse_choice(query.get("branch"), branch_ids, default_branch_id),
            date=date,
            mode=_parse_enum(DayMode, query.get("mode"), DayMode.WEEK),
            day_set=_parse_day_set(query.get("days"), date),
            layout=_parse_enum(Layout, query.get("layout"), default_layout),
            only_mine=offers_only_mine and query.get("mine") == "1",
        )

    def to_query(self) -> dict[str, str]:
        query = {
            "date": self.date.isoformat(),
            "mode": self.mode.value,
            "days": self.day_set.value,
            "layout": self.layout.value,
        }
        if self.branch_id is not None:
            query["branch"] = str(self.branch_id)
        if self.only_mine:
            query["mine"] = "1"
        return query

    def query(self, **changes) -> str:
        """``?…`` of this selection with ``changes`` applied (a relative link)."""
        return "?" + urlencode(replace(self, **changes).to_query())

    # --- what is shown -----------------------------------------------------

    @property
    def weekday_mask(self) -> int:
        """The weekdays shown: the set, or the chosen date's weekday."""
        if self.mode is DayMode.DAY:
            return 1 << self.date.weekday()
        if self.mode is DayMode.WEEK:
            return DaysPattern.MWF.mask | DaysPattern.TTS.mask
        return self.day_set.mask

    def bands(self) -> list[ScheduleSelection]:
        """What the grid stacks: in week mode MWF then TTS (each a set of its
        own), otherwise just this selection."""
        if self.mode is not DayMode.WEEK:
            return [self]
        return [replace(self, mode=DayMode.SET, day_set=pattern) for pattern in DAY_SETS]

    @property
    def week_start(self) -> datetime.date:
        return self.date - datetime.timedelta(days=self.date.weekday())

    @property
    def shown_dates(self) -> list[datetime.date]:
        """Dates whose bookings show: the date itself, or the days of the set
        in the chosen date's week (Monday to Sunday)."""
        return [self.week_start + datetime.timedelta(days=day) for day in self.shown_weekdays]

    @property
    def shown_weekdays(self) -> list[Weekday]:
        return from_mask(self.weekday_mask)

    @property
    def booking_date(self) -> datetime.date:
        """The date a new booking starts on: the chosen date when its weekday
        is shown, otherwise the first shown date of that band.

        A week or a day set stacks several weekdays over one grid, so a click
        on an empty cell has to pick one; the booking form shows it and lets
        the reader change it.
        """
        if self.date.weekday() in {int(day) for day in self.shown_weekdays}:
            return self.date
        return self.shown_dates[0]

    def missing_days(self, weekdays: int) -> bool:
        """Whether a group on ``weekdays`` skips some shown day (set mode only)."""
        return self.mode is DayMode.SET and weekdays & self.weekday_mask != self.weekday_mask

    # --- links -------------------------------------------------------------

    @property
    def step(self) -> datetime.timedelta:
        return ONE_DAY if self.mode is DayMode.DAY else ONE_WEEK

    @property
    def previous_query(self) -> str:
        return self.query(date=self.date - self.step)

    @property
    def next_query(self) -> str:
        return self.query(date=self.date + self.step)

    def today_query(self, today: datetime.date) -> str:
        return self.query(date=today, day_set=_set_of(today))

    @property
    def set_tabs(self) -> list[Tab]:
        """The whole week (MWF and TTS together), MWF, TTS."""
        week = Tab(
            label=gettext("Week"),
            title=gettext("MWF and TTS together"),
            query=self.query(mode=DayMode.WEEK),
            is_current=self.mode is DayMode.WEEK,
        )
        return [
            week,
            *[
                Tab(
                    label=str(pattern.label),
                    title=", ".join(day.abbreviation for day in from_mask(pattern.mask)),
                    query=self.query(mode=DayMode.SET, day_set=pattern),
                    is_current=self.mode is DayMode.SET and self.day_set is pattern,
                )
                for pattern in DAY_SETS
            ],
        ]

    @property
    def day_tabs(self) -> list[Tab]:
        """Mon … Sun of the chosen date's week (switching to single-day mode)."""
        tabs = []
        for day in Weekday:
            date = self.week_start + datetime.timedelta(days=day)
            tabs.append(
                Tab(
                    label=day.abbreviation,
                    query=self.query(mode=DayMode.DAY, date=date),
                    is_current=self.mode is DayMode.DAY and self.date == date,
                )
            )
        return tabs

    def layout_tabs(self, labels: Mapping[Layout, str]) -> list[Tab]:
        return [
            Tab(
                label=labels[layout],
                query=self.query(layout=layout),
                is_current=self.layout is layout,
            )
            for layout in Layout
        ]


# --- parsing ---------------------------------------------------------------


def _parse_date(raw: str | None) -> datetime.date | None:
    try:
        return datetime.date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def _parse_choice(raw: str | None, allowed: Collection[int], default: int | None) -> int | None:
    try:
        value = int(raw) if raw else None
    except ValueError:
        return default
    return value if value in allowed else default


def _parse_enum(enum, raw: str | None, default):
    try:
        return enum(raw)
    except ValueError:
        return default


def _set_of(date: datetime.date) -> DaysPattern:
    """The set holding ``date``'s weekday; MWF for Sunday (in neither)."""
    return DaysPattern.TTS if DaysPattern.TTS.mask & (1 << date.weekday()) else DaysPattern.MWF


def _parse_day_set(raw: str | None, date: datetime.date) -> DaysPattern:
    pattern = _parse_enum(DaysPattern, raw, None)
    return pattern if pattern in DAY_SETS else _set_of(date)
