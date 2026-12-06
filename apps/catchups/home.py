"""Home page parts of catch-ups (``apps.ui.home``).

* Stat «Absences without a catch-up» — the queue length, for whoever reads
  catch-ups (supporters, managers, administrators).
* Panel for supporters: today's planned catch-ups (the user's own first) and
  a link to the queue. Administrators see it too. Each row carries the
  «Done» / «No-show» buttons, and catch-ups of the last two weeks still left
  «Planned» are listed above as «Not marked yet»: once their day passed they
  dropped off the panel and kept holding their absences unnoticed.
"""

from __future__ import annotations

import datetime
from typing import Any

from django.urls import reverse
from django.utils.translation import gettext as _

from apps.ui.home import StatValue

from . import links, tables
from .models import CatchUp, CatchUpStatus
from .policy import can_change_catchups
from .queue import absence_queue

# How far back an unmarked catch-up is still worth a reminder on the home page;
# older ones are left to the catch-up list.
OVERDUE_DAYS = 14


def queue_stat(user, today: datetime.date) -> StatValue:
    count = absence_queue().count()
    return StatValue(
        value=str(count),
        url=links.queue_url(),
        note=_("waiting to be assigned") if count else _("all assigned"),
        alert=count > 0,
    )


def _result_actions(catchup: CatchUp, *, can_change: bool) -> list[tables.Action]:
    """Only «Done» and «No-show»: the panel records results; editing, cancelling
    and archiving stay on the list and the student card."""
    return [
        (action, url)
        for action, url in tables.actions_for(catchup, can_change=can_change, can_restore=False)
        if action is tables.MARK_DONE or action is tables.MARK_NO_SHOW
    ]


def _rows(queryset, user, *, can_change: bool) -> list[dict[str, Any]]:
    catchups = list(
        queryset.select_related("student", "room", "supporter").order_by("date", "start_time", "pk")
    )
    catchups.sort(key=lambda catchup: catchup.supporter_id != user.pk)  # mine first, still by time
    return [
        {"catchup": catchup, "actions": _result_actions(catchup, can_change=can_change)}
        for catchup in catchups
    ]


def supporter_home_panel(user, today: datetime.date, request=None) -> dict[str, Any]:
    can_change = can_change_catchups(user)
    planned = CatchUp.objects.filter(status=CatchUpStatus.PLANNED)
    since = today - datetime.timedelta(days=OVERDUE_DAYS)
    overdue = planned.filter(date__gte=since, date__lt=today)
    return {
        "today": today,
        "catchups": _rows(planned.filter(date=today), user, can_change=can_change),
        "overdue": _rows(overdue, user, can_change=can_change),
        "queue_count": absence_queue().count(),
        "queue_url": links.queue_url(),
        "list_url": links.list_url(),
        "new_url": links.create_url(),
        # The result buttons come back here rather than to the catch-up list.
        "home_url": reverse("dashboard:home"),
    }
