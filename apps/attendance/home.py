"""The teacher's home page panel (``apps.ui.home``): today's lessons and own groups.

A teacher opens the CRM to mark attendance, so the home page starts there:
the lessons that take place today (actual date — a rescheduled lesson shows
on the day it moved to) with how many marks are in, and the teacher's groups.
An administrator gets the same panel for every group (no group list: there
are too many); managers have «My groups» instead.
"""

from __future__ import annotations

import datetime
from typing import Any

from django.db.models import Count, Q

from apps.accounts.roles import Role, user_role
from apps.groups.models import Enrollment, Group, GroupStatus
from apps.groups.policy import visible_groups
from apps.groups.seats import with_enrolled_count

from . import links
from .models import Lesson, LessonStatus


def teacher_home_panel(user, today: datetime.date, request=None) -> dict[str, Any] | None:
    groups = visible_groups(Group.objects.all(), user)
    lessons = list(
        Lesson.objects.filter(group__in=groups)
        .exclude(status=LessonStatus.CANCELLED)
        .with_effective_date()
        .with_effective_time()
        .filter(effective_on=today)
        .annotate(marks=Count("attendances", filter=Q(attendances__archived_at__isnull=True)))
        .select_related("group__room", "group__teacher", "group__level")
        .order_by("effective_at", "pk")
    )
    enrolled = _enrolled_counts({lesson.group_id for lesson in lessons})
    rows = [
        {
            "lesson": lesson,
            "group": lesson.group,
            "marks": lesson.marks,
            "students": enrolled.get(lesson.group_id, 0),
            "sheet_url": links.lesson_sheet_url(lesson),
        }
        for lesson in lessons
    ]
    own_groups = []
    if user_role(user) == Role.TEACHER:
        own_groups = [
            {"group": group, "sheet_url": links.sheet_url(group.pk)}
            for group in with_enrolled_count(
                groups.exclude(status=GroupStatus.FINISHED).select_related(
                    "room", "teacher", "level"
                )
            ).order_by("start_time", "pk")
        ]
    return {"today": today, "rows": rows, "own_groups": own_groups}


def _enrolled_counts(group_ids: set[int]) -> dict[int, int]:
    if not group_ids:
        return {}
    return dict(
        Enrollment.objects.active()
        .filter(group_id__in=group_ids)
        .values_list("group_id")
        .annotate(count=Count("pk"))
        .values_list("group_id", "count")
    )
