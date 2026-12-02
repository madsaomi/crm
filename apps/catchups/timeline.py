"""Catch-ups timeline source."""

from __future__ import annotations

import datetime

from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy

from apps.students.timeline import (
    KIND_CATCHUPS,
    TimelineEvent,
    TimelineSource,
    actor_name,
    register_timeline_source,
)

from .models import CatchUp
from .policy import READ_ROLES


def catchup_events(
    student, user, before: datetime.datetime | None, limit: int
) -> list[TimelineEvent]:
    qs = CatchUp.objects.filter(student=student).select_related(
        "room__branch",
        "supporter",
        "enrollment__group__teacher",
        "enrollment__group__level",
    )
    if before is not None:
        local_before = timezone.localtime(before)
        before_date = local_before.date()
        before_time = local_before.time()
        qs = qs.filter(Q(date__lt=before_date) | Q(date=before_date, start_time__lt=before_time))
    qs = qs.order_by("-date", "-start_time", "-pk")[:limit]

    tz = timezone.get_current_timezone()
    events: list[TimelineEvent] = []
    for catchup in qs:
        at = timezone.make_aware(datetime.datetime.combine(catchup.date, catchup.start_time), tz)
        parts = [str(catchup.room)]
        if catchup.enrollment_id:
            parts.append(str(catchup.enrollment.group))
        extra = catchup.cancel_reason or catchup.reason or catchup.note
        if extra:
            parts.append(extra)
        events.append(
            TimelineEvent(
                at=at,
                kind=KIND_CATCHUPS,
                icon="rotate-clockwise",
                title=_("Catch-up: %(status)s") % {"status": catchup.get_status_display()},
                details=" · ".join(parts),
                actor=actor_name(catchup.supporter),
            )
        )
    return events


def register_catchups_timeline() -> None:
    register_timeline_source(
        TimelineSource(
            key="catchups",
            label=_lazy("Catch-ups"),
            roles=READ_ROLES,
            events=catchup_events,
            kind=KIND_CATCHUPS,
            order=40,
        )
    )
