"""Groups timeline source: enrollments, transfers and leaves."""

from __future__ import annotations

import datetime

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy

from apps.accounts.roles import Role
from apps.students.timeline import (
    KIND_CHANGES,
    TimelineEvent,
    TimelineSource,
    register_timeline_source,
)

from .models import EnrollmentStatus
from .policy import can_see_contracts
from .student_card import student_enrollments


def enrollment_events(
    student, user, before: datetime.datetime | None, limit: int
) -> list[TimelineEvent]:
    qs = student_enrollments(student, user, include_archived=False).select_related(
        "group__teacher",
        "group__level",
        "transferred_from__group__teacher",
        "transferred_from__group__level",
    )
    if before is not None:
        qs = qs.filter(created_at__lt=before)
    qs = qs.order_by("-created_at", "-pk")[:limit]

    show_contract = can_see_contracts(user)
    events: list[TimelineEvent] = []
    for enrollment in qs:
        if enrollment.status == EnrollmentStatus.LEFT:
            title = _("Left group %(group)s") % {"group": enrollment.group}
        elif enrollment.status == EnrollmentStatus.TRANSFERRED:
            title = _("Transferred from %(group)s") % {"group": enrollment.group}
        elif enrollment.transferred_from_id:
            title = _("Transferred to %(group)s") % {"group": enrollment.group}
        else:
            title = _("Enrolled in %(group)s") % {"group": enrollment.group}

        period = f"{enrollment.start_date:%d.%m.%Y}"
        if enrollment.end_date:
            period = f"{period} – {enrollment.end_date:%d.%m.%Y}"
        parts = [period]
        if show_contract and enrollment.contract_number:
            parts.append(enrollment.contract_number)
        if enrollment.left_reason:
            parts.append(enrollment.left_reason)

        events.append(
            TimelineEvent(
                at=enrollment.created_at,
                kind=KIND_CHANGES,
                icon="users-group",
                title=title,
                details=" · ".join(parts),
                url=enrollment.get_absolute_url(),
            )
        )
    return events


def register_groups_timeline() -> None:
    register_timeline_source(
        TimelineSource(
            key="groups_enrollments",
            label=_lazy("Groups"),
            roles=tuple(Role),
            events=enrollment_events,
            kind=KIND_CHANGES,
            order=50,
        )
    )
