"""What fills the schedule grid for a selection: rooms and blocks from its
built-in and registered sources, each block holding only what it shows.

The number of queries does not depend on how many groups or bookings there
are: one for the groups (teacher, level, direction joined, seats
annotated), one for which of them the reader may open, one for the
bookings, one for the rooms.

Rooms are loaded after the blocks: the branch's rooms in use, plus any
archived room a shown block still sits in (legacy data), marked as archived,
so no block is ever hidden for lack of a column.

Access (SPEC §4, §5.9): every grid reader sees every group of the branch,
but a block links to the group card only when the reader may open it
(``policy.openable_group_ids``: a teacher, their own groups). A block holds
teacher, level, time, days and seats: no group object reaches the template,
so no price or student can be shown by mistake.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from typing import ClassVar

from django.contrib.auth.base_user import AbstractBaseUser
from django.db.models import Q

from apps.catalog.models import Room
from apps.groups.models import Group, RoomBooking
from apps.groups.policy import openable_group_ids, visible_groups
from apps.groups.seats import is_full, seats_label, with_enrolled_count
from apps.groups.weekdays import Weekday, from_mask

from .grid import Placement
from .links import booking_url
from .selection import DayMode, ScheduleSelection

BLOCK_TINTS = 8  # .tint-0 … .tint-7 in static/src/input.css


@dataclass(frozen=True, kw_only=True)
class Block:
    """Where a block sits: a room, from ``start`` to ``end`` minutes after midnight."""

    kind: ClassVar[str]
    template_name: ClassVar[str | None] = None
    room_id: int
    start: int
    end: int
    time_label: str

    def placement(self) -> Placement:
        return Placement(lane=self.room_id, start=self.start, end=self.end, item=self)


@dataclass(frozen=True, kw_only=True)
class GroupBlock(Block):
    """A group's lesson; ``url`` is ``None`` when the reader may not open the group.

    ``days_note`` (``Mon, Wed``) is set when the group skips some shown day.
    ``tint`` (0–7) picks the block's colour by direction, so one direction
    reads as one colour across the grid (``.tint-*`` in input.css); the
    grid's legend names the colours, so a block shows only
    ``teacher_short`` and ``level_name`` on one line.
    """

    kind: ClassVar[str] = "group"
    teacher: str
    teacher_short: str  # first name, as the centre writes it on its sheet
    level: str  # "Direction · Level"
    level_name: str
    direction: str
    seats: str
    is_full: bool
    days_note: str | None
    url: str | None
    tint: int


@dataclass(frozen=True, kw_only=True)
class BookingBlock(Block):
    """A one-off booking; ``date_label`` (``Wed 12.11``) names its day when
    several days are shown."""

    kind: ClassVar[str] = "booking"
    reason: str
    date_label: str | None
    url: str


@dataclass(frozen=True)
class Timetable:
    rooms: list[Room]
    blocks: list[Block]

    def placements(self) -> list[Placement]:
        return [block.placement() for block in self.blocks]


BlockSource = Callable[[ScheduleSelection, AbstractBaseUser], list[Block]]
_block_sources: list[BlockSource] = []


def register_block_source(source: BlockSource) -> None:
    """Add a source of blocks for the selected branch and dates."""
    if source not in _block_sources:
        _block_sources.append(source)


def timetable_for(selection: ScheduleSelection, reader: AbstractBaseUser) -> Timetable:
    """Rooms and blocks of the selected branch, date and days for ``reader``."""
    if selection.branch_id is None:
        return Timetable(rooms=[], blocks=[])
    blocks: list[Block] = [*group_blocks(selection, reader), *booking_blocks(selection)]
    for source in _block_sources:
        blocks.extend(source(selection, reader))
    return Timetable(rooms=_rooms_for(selection.branch_id, blocks), blocks=blocks)


def _rooms_for(branch_id: int, blocks: Iterable[Block]) -> list[Room]:
    """The branch's rooms in use, and any archived room one of ``blocks`` sits
    in, in one query; by name, numbers in number order (2 before 10)."""
    used = {block.room_id for block in blocks}
    rooms = Room.all_objects.filter(
        Q(branch_id=branch_id, archived_at__isnull=True) | Q(pk__in=used)
    )
    return sorted(rooms, key=room_sort_key)


def room_sort_key(room: Room) -> tuple:
    """``2`` before ``10``, ``A1`` before ``A10``: digit runs compare as numbers."""
    parts = re.split(r"(\d+)", room.name.casefold())
    return (tuple((0, int(part)) if part.isdigit() else (1, part) for part in parts), room.pk)


def group_blocks(selection: ScheduleSelection, reader: AbstractBaseUser) -> list[GroupBlock]:
    """Groups of the selected branch running on the selected date and meeting
    on a shown weekday; with "only mine", the reader's own (``visible_groups``)."""
    groups = (
        Group.objects.running_on(selection.date)
        .meeting_on_any(selection.weekday_mask)
        .filter(room__branch_id=selection.branch_id)
        .select_related("teacher", "level__direction")
        .order_by("start_time", "pk")
    )
    if selection.only_mine:
        groups = visible_groups(groups, reader)
    groups = list(with_enrolled_count(groups))
    openable = openable_group_ids((group.pk for group in groups), reader) if groups else set()
    return [_group_block(group, selection, openable=group.pk in openable) for group in groups]


def booking_blocks(selection: ScheduleSelection) -> list[BookingBlock]:
    """Bookings of the selected branch on the shown dates."""
    bookings = RoomBooking.objects.filter(
        room__branch_id=selection.branch_id, date__in=selection.shown_dates
    ).order_by("date", "start_time", "pk")
    several_days = selection.mode is DayMode.SET
    return [_booking_block(booking, with_date=several_days) for booking in bookings]


def _group_block(group: Group, selection: ScheduleSelection, *, openable: bool) -> GroupBlock:
    return GroupBlock(
        room_id=group.room_id,
        start=group.start_minute,
        end=group.end_minute,
        time_label=f"{group.start_time:%H:%M}–{group.end_time:%H:%M}",
        teacher=str(group.teacher),
        teacher_short=group.teacher.first_name or str(group.teacher),
        level=str(group.level),
        level_name=group.level.name,
        direction=group.level.direction.name,
        seats=seats_label(group),
        is_full=is_full(group),
        days_note=_days_note(group.weekdays, selection),
        url=group.get_absolute_url() if openable else None,
        tint=group.level.direction_id % BLOCK_TINTS,
    )


def _booking_block(booking: RoomBooking, *, with_date: bool) -> BookingBlock:
    return BookingBlock(
        room_id=booking.room_id,
        start=booking.start_minute,
        end=booking.end_minute,
        time_label=booking.time_label,
        reason=booking.reason,
        date_label=grid_date_label(booking.date) if with_date else None,
        url=booking_url(booking),
    )


def _days_note(weekdays: int, selection: ScheduleSelection) -> str | None:
    """``Mon, Wed`` for a group that skips some day of the shown set."""
    if not selection.missing_days(weekdays):
        return None
    return ", ".join(day.abbreviation for day in from_mask(weekdays))


def grid_date_label(day: date) -> str:
    """``Wed 12.11``."""
    return f"{Weekday(day.weekday()).abbreviation} {day:%d.%m}"
