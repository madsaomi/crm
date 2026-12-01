"""Who takes a room (or a teacher) when: the overlap rules between groups and
one-off room bookings (SPEC §5.9), in one place.

The date window lives here and only here: a booking dated before ``today``
is history and blocks nothing, in either direction. A group is not refused
for a past booking, and a past booking can still be edited (its reason, say)
whatever groups now run at that time. ``today`` is always passed in, never
read from the clock in this module: ``apps.groups.services`` read it once per
call, and the models' ``clean()`` / ``validate_restore()`` hooks (the
framework's entry points) read it there.

Each function answers for one record what it clashes with. They return
the clashing rows; ``Group.validate_schedule`` and
``RoomBooking.validate_schedule`` turn them into messages. Days and dates
are compared in the database; times in Python on the few candidates left
(time arithmetic is not portable across databases).

The models import this module inside their methods (it imports them).
"""

from __future__ import annotations

# Import cycle, on purpose: this module reads ``Group`` and ``RoomBooking``
# at import time, and the models' ``group_conflicts`` / ``booking_conflicts``
# delegate here with a local ``from . import occupancy`` inside the method,
# so ``models`` never imports this module while it is still loading.
import datetime
from collections.abc import Callable

from django.db.models import Q
from django.db.models.functions import ExtractIsoWeekDay
from django.utils.translation import gettext

from .models import Group, GroupStatus, RoomBooking
from .timespans import spans_overlap
from .weekdays import from_mask


def is_history(booking: RoomBooking, *, today: datetime.date) -> bool:
    """A booking before ``today`` is over: it neither blocks nor is blocked."""
    return booking.date < today


def moves_into_the_past(
    booking: RoomBooking, *, stored: RoomBooking | None, today: datetime.date
) -> bool:
    """Whether saving ``booking`` would book a past date: a new booking before
    ``today``, or an edit that moves a booking (room, date or times) onto such
    a date. Editing a past booking in place (its reason) is allowed."""
    if booking.date is None or not is_history(booking, today=today):
        return False
    if stored is None:
        return True
    return _slot(stored) != _slot(booking)


def room_taken_message(group: Group) -> str:
    """The refusal naming the group that takes the room at that time."""
    return gettext("The room is taken at this time by group “%(group)s”.") % {"group": group}


# --- what a group clashes with -----------------------------------------------


def groups_clashing_with_group(group: Group) -> list[Group]:
    """Other groups (not archived, not finished) sharing ``group``'s room or
    teacher on a common weekday, at an overlapping time, within overlapping
    course dates. Groups are weekly: this does not depend on today."""
    if not _group_books_time(group):
        return []
    candidates = (
        Group.objects.exclude(status=GroupStatus.FINISHED)
        .filter(Q(room_id=group.room_id) | Q(teacher_id=group.teacher_id))
        .meeting_on_any(group.weekdays)
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=group.start_date))
        .select_related("teacher", "level")
        .order_by("start_time", "pk")
    )
    if group.pk is not None:
        candidates = candidates.exclude(pk=group.pk)
    if group.end_date is not None:
        candidates = candidates.filter(start_date__lte=group.end_date)
    return [other for other in candidates if _overlap(group, other)]


def bookings_clashing_with_group(group: Group, *, today: datetime.date) -> list[RoomBooking]:
    """Bookings of ``group``'s room from ``today`` on (not archived) that fall
    on a lesson day of the course at an overlapping time."""
    if not _group_books_time(group):
        return []
    bookings = RoomBooking.objects.filter(
        room_id=group.room_id, date__gte=max(today, group.start_date)
    )
    if group.end_date is not None:
        bookings = bookings.filter(date__lte=group.end_date)
    iso_weekdays = [day + 1 for day in from_mask(group.weekdays)]
    bookings = (
        bookings.annotate(iso_weekday=ExtractIsoWeekDay("date"))
        .filter(iso_weekday__in=iso_weekdays)
        .order_by("date", "start_time", "pk")
    )
    return [booking for booking in bookings if _overlap(group, booking)]


# --- what a booking clashes with ---------------------------------------------


def groups_clashing_with_booking(booking: RoomBooking, *, today: datetime.date) -> list[Group]:
    """Groups running on ``booking``'s date in its room, meeting that weekday,
    at an overlapping time; none for a booking in the past."""
    if not _booking_books_time(booking, today=today):
        return []
    groups = (
        Group.objects.running_on(booking.date)
        .filter(room_id=booking.room_id)
        .meeting_on_any(1 << booking.date.weekday())
        .select_related("teacher", "level")
        .order_by("start_time", "pk")
    )
    return [group for group in groups if _overlap(booking, group)]


def bookings_clashing_with_booking(
    booking: RoomBooking, *, today: datetime.date
) -> list[RoomBooking]:
    """Other bookings (not archived) of the room that day at an overlapping
    time; none for a booking in the past."""
    if not _booking_books_time(booking, today=today):
        return []
    others = RoomBooking.objects.filter(
        room_id=booking.room_id,
        date=booking.date,
        start_time__lt=booking.end_time,
        end_time__gt=booking.start_time,
    )
    if booking.pk is not None:
        others = others.exclude(pk=booking.pk)
    return list(others)


def teacher_groups_clashing_with_booking(
    booking: RoomBooking, teacher_id: int, *, today: datetime.date
) -> list[Group]:
    """Other groups of ``teacher_id`` that run on ``booking``'s date, meeting
    that weekday, at an overlapping time; none for a booking in the past.

    The teacher's own weekly schedule, for a one-off move of a lesson: a group
    the teacher leads at this time occupies the teacher even though the room
    may be free (Q-12). A specific lesson of that group cancelled on the day
    is handled by the caller, which knows the ``Lesson`` rows.
    """
    if not _booking_books_time(booking, today=today):
        return []
    groups = (
        Group.objects.running_on(booking.date)
        .filter(teacher_id=teacher_id)
        .meeting_on_any(1 << booking.date.weekday())
        .select_related("teacher", "level")
        .order_by("start_time", "pk")
    )
    return [group for group in groups if _overlap(booking, group)]


# --- helpers -----------------------------------------------------------------


def _slot(booking: RoomBooking) -> tuple:
    return (booking.room_id, booking.date, booking.start_time, booking.end_time)


def _overlap(one: Group | RoomBooking, other: Group | RoomBooking) -> bool:
    return spans_overlap(one.start_minute, one.end_minute, other.start_minute, other.end_minute)


def _group_books_time(group: Group) -> bool:
    """A finished or archived group, or one not filled in yet, takes no time."""
    return group.books_time


def _booking_books_time(booking: RoomBooking, *, today: datetime.date) -> bool:
    """An archived, past or incomplete booking takes no time."""
    if booking.is_archived:
        return False
    if None in (booking.room_id, booking.date, booking.start_time, booking.end_time):
        return False
    return booking.start_time < booking.end_time and not is_history(booking, today=today)


# --- other room occupants (an extension point) -------------------------------


# A checker registered by an app that occupies rooms but is not imported here
# (``apps.catchups``): it returns the clash messages for a proposed room slot.
# Keeping the checkers behind this registry lets ``groups`` refuse a group or a
# booking that would sit on a catch-up without ever importing ``catchups``.
RoomOccupancyChecker = Callable[..., list[str]]

_room_occupancy_checkers: list[RoomOccupancyChecker] = []


def register_room_occupancy_checker(checker: RoomOccupancyChecker) -> None:
    """Register a checker for a room occupant this app does not know about.

    Called once from the other app's ``AppConfig.ready()``. The checker is
    called with keyword arguments describing a proposed slot — either a single
    date (``date``, ``start_time``, ``end_time``) or a weekly one (``weekdays``,
    ``start_date``, ``end_date``, ``start_time``, ``end_time``) — plus ``room``
    and ``today``, and returns the messages of the occupants it clashes with.
    """
    _room_occupancy_checkers.append(checker)


def other_occupant_messages(
    room,
    *,
    today: datetime.date,
    date: datetime.date | None = None,
    weekdays: int | None = None,
    start_date: datetime.date | None = None,
    end_date: datetime.date | None = None,
    start_time: datetime.time | None = None,
    end_time: datetime.time | None = None,
) -> list[str]:
    """Clash messages from every registered checker for the proposed slot."""
    messages: list[str] = []
    for checker in _room_occupancy_checkers:
        messages += checker(
            room=room,
            today=today,
            date=date,
            weekdays=weekdays,
            start_date=start_date,
            end_date=end_date,
            start_time=start_time,
            end_time=end_time,
        )
    return messages
