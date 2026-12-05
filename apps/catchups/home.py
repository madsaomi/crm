"""Home page parts of catch-ups (``apps.ui.home``).

* Stat «Absences without a catch-up» — the queue length, for whoever reads
  catch-ups (supporters, managers, administrators).
* Panel for supporters: today's planned catch-ups (the user's own first) and
  a link to the queue. Administrators see it too.
"""

from __future__ import annotations

import datetime
from typing import Any

from django.utils.translation import gettext as _

from apps.ui.home import StatValue

from . import links
from .models import CatchUp, CatchUpStatus
from .queue import absence_queue


def queue_stat(user, today: datetime.date) -> StatValue:
    count = absence_queue().count()
    return StatValue(
        value=str(count),
        url=links.queue_url(),
        note=_("waiting to be assigned") if count else _("all assigned"),
        alert=count > 0,
    )


def supporter_home_panel(user, today: datetime.date, request=None) -> dict[str, Any]:
    planned = list(
        CatchUp.objects.filter(status=CatchUpStatus.PLANNED, date=today)
        .select_related("student", "room", "supporter")
        .order_by("start_time", "pk")
    )
    planned.sort(key=lambda catchup: catchup.supporter_id != user.pk)  # mine first, still by time
    return {
        "today": today,
        "catchups": planned,
        "queue_count": absence_queue().count(),
        "queue_url": links.queue_url(),
        "list_url": links.list_url(),
        "new_url": links.create_url(),
    }
