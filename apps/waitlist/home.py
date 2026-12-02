"""Home page stat of the waiting list (``apps.ui.home``): applications in work."""

from __future__ import annotations

import datetime

from django.db.models import Count, Q
from django.urls import reverse
from django.utils.translation import gettext as _

from apps.ui.home import StatValue

from .models import ACTIVE_STATUSES, Application, ApplicationStatus


def active_applications_stat(user, today: datetime.date) -> StatValue:
    counts = Application.objects.filter(status__in=ACTIVE_STATUSES).aggregate(
        active=Count("pk"), new=Count("pk", filter=Q(status=ApplicationStatus.NEW))
    )
    return StatValue(
        value=str(counts["active"]),
        url=reverse("waitlist:application_list"),
        note=_("%(count)d new") % {"count": counts["new"]},
    )
