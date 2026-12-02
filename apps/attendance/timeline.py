"""Attendance timeline source: absences and excused marks in visible groups."""

from __future__ import annotations

import datetime

from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _lazy

from apps.groups.models import Group
from apps.groups.policy import visible_groups
from apps.students.timeline import (
    KIND_ATTENDANCE,
    TimelineEvent,
    TimelineSource,
    register_timeline_source,
)

from .links import sheet_url
from .models import Attendance, AttendanceStatus
from .policy import ATTENDANCE_READ_ROLES


def attendance_events(
    student, user, before: datetime.datetime | None, limit: int
) -> list[TimelineEvent]:
    allowed_groups = visible_groups(Group.all_objects.all(), user)
    qs = Attendance.objects.filter(
        enrollment__student=student,
        lesson__group__in=allowed_groups,
        status__in=(AttendanceStatus.ABSENT, AttendanceStatus.EXCUSED),
    ).select_related("lesson__group__teacher", "lesson__group__level")

    if before is not None:
        before_date = timezone.localdate(before)
        qs = qs.filter(
            Q(lesson__rescheduled_to_date__lte=before_date)
            | Q(lesson__rescheduled_to_date__isnull=True, lesson__date__lte=before_date)
        )
        fetch_limit = limit + 10
    else:
        fetch_limit = limit

    qs = qs.order_by("-lesson__date", "-lesson__start_time", "-pk")[:fetch_limit]

    tz = timezone.get_current_timezone()
    events: list[TimelineEvent] = []
    for mark in qs:
        lesson = mark.lesson
        at = timezone.make_aware(
            datetime.datetime.combine(lesson.effective_date, lesson.effective_time), tz
        )
        if before is not None and at >= before:
            continue
        events.append(
            TimelineEvent(
                at=at,
                kind=KIND_ATTENDANCE,
                icon="calendar-event",
                title=f"{mark.get_status_display()} · {lesson.group}",
                details=mark.note,
                url=sheet_url(lesson.group_id, lesson.effective_date.replace(day=1)),
            )
        )
        if len(events) >= limit:
            break
    return events


def register_attendance_timeline() -> None:
    register_timeline_source(
        TimelineSource(
            key="attendance_marks",
            label=_lazy("Attendance"),
            roles=ATTENDANCE_READ_ROLES,
            events=attendance_events,
            kind=KIND_ATTENDANCE,
            order=30,
        )
    )
