"""Waitlist timeline source: student applications."""

from __future__ import annotations

import datetime

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy

from apps.students.timeline import (
    KIND_CHANGES,
    TimelineEvent,
    TimelineSource,
    register_timeline_source,
)

from .models import Application
from .policy import WAITLIST_ROLES


def application_events(
    student, user, before: datetime.datetime | None, limit: int
) -> list[TimelineEvent]:
    qs = Application.objects.filter(student=student).select_related(
        "direction", "level", "branch"
    )
    if before is not None:
        qs = qs.filter(created_at__lt=before)
    qs = qs.order_by("-created_at", "-pk")[:limit]

    events: list[TimelineEvent] = []
    for application in qs:
        parts = []
        if application.level_id:
            parts.append(str(application.level))
        if application.branch_id:
            parts.append(str(application.branch))
        if application.status_reason:
            parts.append(application.status_reason)
        elif application.constraints:
            parts.append(application.constraints)
        events.append(
            TimelineEvent(
                at=application.created_at,
                kind=KIND_CHANGES,
                icon="clipboard-list",
                title=_("Application: %(direction)s (%(status)s)")
                % {
                    "direction": application.direction,
                    "status": application.get_status_display(),
                },
                details=" · ".join(parts),
                url=application.get_absolute_url(),
            )
        )
    return events


def register_waitlist_timeline() -> None:
    register_timeline_source(
        TimelineSource(
            key="waitlist_applications",
            label=_lazy("Applications"),
            roles=WAITLIST_ROLES,
            events=application_events,
            kind=KIND_CHANGES,
            order=60,
        )
    )
