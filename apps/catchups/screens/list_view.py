"""The catch-ups list with its filters and columns."""

from __future__ import annotations

from typing import Any

from django.db.models import Q, QuerySet
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from apps.accounts.models import User
from apps.accounts.roles import Role
from apps.catalog.choices import branch_choices
from apps.students.models import Student
from apps.ui.listing import Column, ListFilter
from apps.ui.views import ArchivableListView

from .. import realtime
from ..models import CatchUp, CatchUpStatus
from ..tables import ALL_ACTIONS
from .base import CatchUpSection


def _slot(catchup: CatchUp) -> str:
    return f"{catchup.date:%d.%m.%Y} {catchup.start_time:%H:%M}"


def _missed_dates(catchup: CatchUp) -> str:
    dates = [f"{mark.lesson.effective_date:%d.%m}" for mark in catchup.missed.all()]
    return ", ".join(dates) if dates else "—"


def _status_badge(catchup: CatchUp) -> str | None:
    return (
        catchup.get_status_display()
        if catchup.status
        in (
            CatchUpStatus.NO_SHOW,
            CatchUpStatus.CANCELLED,
        )
        else None
    )


def _supporter_choices(user) -> list[tuple[int, str]]:
    supporters = User.objects.filter(role=Role.SUPPORTER).order_by(
        "first_name", "last_name", "username"
    )
    return [(supporter.pk, str(supporter)) for supporter in supporters]


def _period_condition(period: str) -> Q:
    today = timezone.localdate()
    return {
        "today": Q(date=today),
        "upcoming": Q(date__gte=today),
        "past": Q(date__lt=today),
    }[period]


def _period_choices(user) -> list[tuple[str, Any]]:
    return [("upcoming", _("From today on")), ("today", _("Today")), ("past", _("Past"))]


class CatchUpListView(CatchUpSection, ArchivableListView):
    """The catch-ups, newest first; the status filter defaults to «Planned»."""

    nav_key = "list"
    live_fragments = {"live-list": "ui/list_rows.html"}
    select_related = (
        "student",
        "room__branch",
        "supporter",
        "enrollment__group__teacher",
        "enrollment__group__level",
    )
    prefetch_related = ("missed__lesson",)
    create_label = gettext_lazy("Schedule a catch-up")
    filters = (
        ListFilter(
            param="status",
            label=gettext_lazy("Status"),
            lookup="status",
            choices=lambda user: CatchUpStatus.choices,
        ),
        ListFilter(
            param="supporter",
            label=gettext_lazy("Supporter"),
            lookup="supporter",
            choices=_supporter_choices,
        ),
        ListFilter(
            param="period",
            label=gettext_lazy("Date"),
            lookup=_period_condition,
            choices=_period_choices,
        ),
        ListFilter(
            param="branch",
            label=gettext_lazy("Branch"),
            lookup="room__branch",
            choices=branch_choices,
        ),
    )
    columns = (
        Column(label=gettext_lazy("Date and time"), value=_slot, sort="date"),
        Column(label=gettext_lazy("Student"), value="student", link=Student.get_absolute_url),
        Column(label=gettext_lazy("Room"), value="room"),
        Column(label=gettext_lazy("Supporter"), value="supporter", sort="supporter__last_name"),
        Column(label=gettext_lazy("Missed"), value=_missed_dates),
        Column(
            label=gettext_lazy("Status"),
            value=lambda catchup: catchup.get_status_display(),
            sort="status",
            badge=_status_badge,
        ),
    )
    empty_text = gettext_lazy("No catch-ups yet.")

    def get_create_url_name(self) -> str:
        return "catchups:catchup_create"

    def get_row_actions(self) -> tuple:
        return ALL_ACTIONS

    def get_queryset(self) -> QuerySet:
        queryset = super().get_queryset()
        if self.request.GET.get("status") is None:
            queryset = queryset.filter(status=CatchUpStatus.PLANNED)
        return queryset

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        if self.request.GET.get("status") is None:
            context["filters"] = [
                (f, options, CatchUpStatus.PLANNED if f.param == "status" else current)
                for f, options, current in context["filters"]
            ]
        context["page_title"] = _("Catch-ups")
        context["realtime_list_topic"] = realtime.LIST_TOPIC
        return context
