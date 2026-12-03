"""Schedule screens (SPEC §5.9): the grid of rooms × time, and one-off room
bookings (list, card, add / edit, archive / restore).

A top-level section ("Schedule" in the header) with two sidebar items.
Administrators, managers, supporters and teachers read both; administrators
and managers book rooms; restoring follows the CRM default (administrators,
SPEC §6.1). Bookings are saved, archived and restored through
``apps.groups.services``, which check overlaps with the room locked.
"""

from __future__ import annotations

import datetime
from typing import Any
from urllib.parse import quote

from django.db.models import Q, QuerySet
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView

from apps.accounts.roles import Role, can_act_as
from apps.catalog.choices import branch_choices
from apps.catalog.models import Branch, Room
from apps.groups import services
from apps.groups.models import RoomBooking
from apps.groups.policy import is_teacher
from apps.groups.timespans import MINUTES_PER_DAY
from apps.realtime.topics import topic_for_page
from apps.ui.listing import Column, ListFilter
from apps.ui.views import (
    ArchivableDetailView,
    ArchivableListView,
    ArchiveView,
    ReadRequiredMixin,
    RestoreView,
    ScreenMixin,
    SectionAccessMixin,
    WriteCreateView,
    WriteUpdateView,
    safe_next_url,
)

from . import timetable
from .grid import DEFAULT_DAY, Layout, TimeRange, build_grid, minute_label
from .links import booking_url
from .selection import DayMode, ScheduleSelection

SCHEDULE_READ_ROLES = (Role.ADMIN, Role.MANAGER, Role.SUPPORTER, Role.TEACHER)
SCHEDULE_TOPIC = topic_for_page("/schedule/")
LAYOUT_SESSION_KEY = "schedule_layout"
LAYOUT_LABELS = {
    Layout.ROOMS_AS_COLUMNS: _("Rooms across"),
    Layout.TIMES_AS_COLUMNS: _("Time across"),
}


class ScheduleScreen(ScreenMixin):
    """Header section and sidebar shared by the grid and the booking screens."""

    section_key = "schedule"


class GridSection(SectionAccessMixin, ScheduleScreen):
    read_roles = SCHEDULE_READ_ROLES
    list_url_name = "schedule:grid"
    nav_key = "grid"


def schedule_topic_access(user, key):
    return GridSection().can_read(user)


class BookingSection(SectionAccessMixin, ScheduleScreen):
    """Shared by every booking screen; ``archivable_urls`` checks the views agree."""

    model = RoomBooking
    url_prefix = "schedule:booking"
    nav_key = "bookings"
    read_roles = SCHEDULE_READ_ROLES
    write_roles = (Role.ADMIN, Role.MANAGER)
    # The add button of the bookings list and of the grid.
    create_label = _("Book a room")


# --- the grid --------------------------------------------------------------


def _default_branch_id(user, branches: list[Branch]) -> int | None:
    """The user's branch when they work at exactly one, else the first by name."""
    shown = {branch.pk for branch in branches}
    own = [pk for pk in user.branches.values_list("pk", flat=True) if pk in shown]
    if len(own) == 1:
        return own[0]
    return branches[0].pk if branches else None


class ScheduleGridView(GridSection, ReadRequiredMixin, TemplateView):
    """Rooms × time for one branch, date and day (or set of days).

    Every choice is a GET parameter (``apps.schedule.selection``); the
    layout is also remembered in the session, so it sticks between visits.
    """

    template_name = "schedule/grid.html"

    def get_selection(self, branches: list[Branch]) -> ScheduleSelection:
        user = self.request.user
        session = self.request.session
        remembered = session.get(LAYOUT_SESSION_KEY, Layout.ROOMS_AS_COLUMNS.value)
        selection = ScheduleSelection.from_query(
            self.request.GET,
            today=timezone.localdate(),
            branch_ids={branch.pk for branch in branches},
            default_branch_id=_default_branch_id(user, branches),
            default_layout=Layout(remembered) if remembered in Layout else Layout.ROOMS_AS_COLUMNS,
            offers_only_mine=is_teacher(user),
        )
        if session.get(LAYOUT_SESSION_KEY) != selection.layout.value:
            session[LAYOUT_SESSION_KEY] = selection.layout.value
        return selection

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        user = self.request.user
        branches = list(Branch.objects.order_by("name", "pk"))
        selection = self.get_selection(branches)
        bands = self.get_bands(selection)
        today = timezone.localdate()
        book_url = self._book_url(selection)
        context.update(
            page_title=_("Schedule"),
            realtime_topic=SCHEDULE_TOPIC,
            selection=selection,
            branches=branches,
            rooms=bands[0]["rooms"],
            bands=bands,
            grid=bands[0]["grid"],
            legend=_legend(band["blocks"] for band in bands),
            layout_tabs=selection.layout_tabs(LAYOUT_LABELS),
            today_query=selection.today_query(today),
            is_today=selection.date == today,
            offers_only_mine=is_teacher(user),
            book_url=book_url,
            # A free slot books that room and time, then comes back here. Only
            # on one future day: in week or set mode a slot is several dates.
            slot_book_url=(
                f"{book_url}&next={quote(self.request.get_full_path())}"
                if book_url and selection.mode is DayMode.DAY and selection.date >= today
                else None
            ),
            book_label=BookingSection.create_label,
            has_blocks=any(band["blocks"] for band in bands),
            is_filtered=bool(self.request.GET),
        )
        return context

    def get_bands(self, selection: ScheduleSelection) -> list[dict[str, Any]]:
        """One grid per band (MWF and TTS in week mode, else one), over the
        same rooms and hours, so the bands' columns line up."""
        user = self.request.user
        tables = [(band, timetable.timetable_for(band, user)) for band in selection.bands()]
        rooms = {room.pk: room for _band, table in tables for room in table.rooms}
        lanes = [(room.pk, room) for room in sorted(rooms.values(), key=timetable.room_sort_key)]
        placements = [(band, table.placements()) for band, table in tables]
        time_range = TimeRange.covering(
            ((p.start, p.end) for _band, items in placements for p in items), default=DEFAULT_DAY
        )
        week = len(tables) > 1
        return [
            {
                "label": band.day_set.label if week else None,
                "days": ", ".join(day.abbreviation for day in band.shown_weekdays),
                "rooms": [room for _pk, room in lanes],
                "blocks": table.blocks,
                "grid": build_grid(lanes, items, time_range, selection.layout),
            }
            for (band, table), (_same, items) in zip(tables, placements, strict=True)
        ]

    def _book_url(self, selection: ScheduleSelection) -> str | None:
        if not can_act_as(self.request.user, *BookingSection.write_roles):
            return None
        return f"{reverse('schedule:booking_create')}?date={selection.date.isoformat()}"


def _legend(block_lists) -> list[tuple[int, str]]:
    """``(tint, direction)`` of the groups shown, by direction name: the key to
    the colours, since a block itself names only teacher and level."""
    seen: dict[str, int] = {}
    for blocks in block_lists:
        for block in blocks:
            if block.kind == "group":
                seen.setdefault(block.direction, block.tint)
    by_name = sorted(seen.items(), key=lambda item: item[0].casefold())
    return [(tint, name) for name, tint in by_name]


# --- bookings --------------------------------------------------------------


def _period_condition(period: str) -> Q:
    today = timezone.localdate()
    return {
        "today": Q(date=today),
        "upcoming": Q(date__gte=today),
        "past": Q(date__lt=today),
    }[period]


def _period_choices(user) -> list[tuple[str, Any]]:
    return [("upcoming", _("From today on")), ("today", _("Today")), ("past", _("Past"))]


# How long a booking made from a free slot of the grid lasts at first.
SLOT_BOOKING_MINUTES = 60


def _parse_minute(raw: str) -> int | None:
    """``"14:30"`` → minutes after midnight; ``None`` unless a valid ``HH:MM``."""
    try:
        moment = datetime.datetime.strptime(raw, "%H:%M")
    except ValueError:
        return None
    return moment.hour * 60 + moment.minute


class BookingListView(BookingSection, ArchivableListView):
    select_related = ("room__branch", "created_by")
    filters = (
        ListFilter(
            param="branch", label=_("Branch"), lookup="room__branch", choices=branch_choices
        ),
        ListFilter(
            param="period", label=_("Date"), lookup=_period_condition, choices=_period_choices
        ),
    )
    columns = (
        Column(
            label=_("Date"),
            value=lambda booking: f"{booking.date:%d.%m.%Y}",
            link=booking_url,
        ),
        Column(label=_("Time"), value="time_label"),
        Column(label=_("Branch · room"), value="room"),
        Column(label=_("Reason"), value="reason"),
        Column(label=_("Booked by"), value=lambda booking: booking.created_by or "—"),
    )
    empty_text = _("No room bookings yet.")

    # Bookings are listed oldest first and a new one is never in the past, so
    # with no date filter page 1 fills up with history. The bare URL (the
    # sidebar link) therefore lists from today on; «All» sends ``period=``
    # (present but empty), which still lists every date.
    DEFAULT_PERIOD = "upcoming"

    def uses_default_period(self) -> bool:
        return "period" not in self.request.GET

    def get_queryset(self) -> QuerySet:
        queryset = super().get_queryset()
        if self.uses_default_period():
            queryset = queryset.filter(_period_condition(self.DEFAULT_PERIOD))
        return queryset

    def get_saved_view_extra_params(self) -> dict[str, str]:
        # A saved «All» must keep its empty ``period``, or it would reopen on
        # the default (saved views drop empty values).
        extra = super().get_saved_view_extra_params()
        if not self.uses_default_period() and not self.request.GET.get("period"):
            extra = {**extra, "period": ""}
        return extra

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        if self.uses_default_period():
            # The select shows the default it applies; «Reset» stays hidden.
            context["filters"] = [
                (f, options, self.DEFAULT_PERIOD if f.param == "period" else current)
                for f, options, current in context["filters"]
            ]
            context["empty_text"] = _("No upcoming room bookings.")
        return context


class BookingDetailView(BookingSection, ArchivableDetailView):
    template_name = "schedule/booking_detail.html"

    def get_queryset(self) -> QuerySet:
        return super().get_queryset().select_related("room__branch", "created_by")


class BookingFormMixin:
    def get_success_url(self) -> str:
        # Booked from a free slot of the grid: back to that grid (``?next=``).
        return safe_next_url(self.request, self.request.GET.get("next")) or booking_url(self.object)

    def save_forms(self, form) -> RoomBooking:
        # The form checked overlaps already; ``save_booking`` checks again with
        # the room locked, so a group or booking saved at the same moment cannot slip in.
        return services.save_booking(form.save(commit=False), by=self.request.user)


class BookingCreateView(BookingSection, BookingFormMixin, WriteCreateView):
    def get_initial(self) -> dict[str, Any]:
        """The grid's "Book a room" passes its date (``?date=``); a free slot of
        the grid also passes its room and start (``?room=&start_time=HH:MM``),
        and the booking then lasts an hour. Values that are not a live room or
        a time are ignored."""
        initial = super().get_initial()
        query = self.request.GET
        if query.get("date"):
            initial["date"] = query["date"]
        room = query.get("room", "")
        if room.isdecimal() and Room.objects.filter(pk=room).exists():
            initial["room"] = int(room)
        start = _parse_minute(query.get("start_time", ""))
        if start is not None:
            initial["start_time"] = minute_label(start)
            if start + SLOT_BOOKING_MINUTES < MINUTES_PER_DAY:
                initial["end_time"] = minute_label(start + SLOT_BOOKING_MINUTES)
        return initial

    def get_cancel_url(self) -> str:
        next_url = safe_next_url(self.request, self.request.GET.get("next"))
        return next_url or super().get_cancel_url()


class BookingUpdateView(BookingSection, BookingFormMixin, WriteUpdateView):
    def get_cancel_url(self) -> str:
        return booking_url(self.object)


class BookingArchiveView(BookingSection, ArchiveView):
    def archive_record(self, obj: RoomBooking) -> bool:
        return services.archive_booking(obj, by=self.request.user)


class BookingRestoreView(BookingSection, RestoreView):
    """Restores with the room locked, so the overlap check is race-safe."""

    def restore_record(self, obj: RoomBooking) -> bool:
        return services.restore_booking(obj, by=self.request.user)
