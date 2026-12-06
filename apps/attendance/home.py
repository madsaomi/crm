"""The teacher's home page panel (``apps.ui.home``): today's lessons and own groups.

A teacher opens the CRM to mark attendance, so the home page starts there:
the lessons that take place today (actual date — a rescheduled lesson shows
on the day it moved to) with how many marks are in, the lessons of the last
two weeks still missing marks (once its day is over a lesson left the home
page, and a forgotten mark went unnoticed), and the teacher's groups.
An administrator gets the same panel for every group (no group list: there
are too many); managers have «My groups» instead.
"""

from __future__ import annotations

import datetime
from collections import defaultdict
from typing import Any

from django.db.models import Count, Q

from apps.accounts.roles import Role, user_role
from apps.groups.models import Enrollment, Group, GroupStatus
from apps.groups.policy import visible_groups
from apps.groups.seats import with_enrolled_count

from . import links
from .models import Attendance, Lesson, LessonStatus, enrollment_covers

# How far back «Not fully marked» looks, and how many lessons it lists: a
# reminder of recent gaps, not an audit of the whole course.
UNMARKED_DAYS = 14
UNMARKED_LIMIT = 10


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
    return {
        "today": today,
        "rows": rows,
        "unmarked": _unmarked(groups, today),
        "own_groups": own_groups,
    }


def _unmarked(groups, today: datetime.date) -> list[dict[str, Any]]:
    """Lessons of the last ``UNMARKED_DAYS`` days (before today) where a student
    who studied in the group that day has no mark, newest first.

    «Expected» is worked out per lesson with ``enrollment_covers`` over every
    non-archived enrollment of the group, not the students enrolled now: one who
    joined later must not keep an old lesson incomplete, and one who has left
    since still had to be marked. Three queries whatever the number of lessons.
    """
    lessons = list(
        Lesson.objects.filter(group__in=groups)
        .exclude(status=LessonStatus.CANCELLED)
        .with_effective_date()
        .with_effective_time()
        .filter(
            effective_on__gte=today - datetime.timedelta(days=UNMARKED_DAYS),
            effective_on__lt=today,
        )
        .select_related("group__teacher", "group__level")
        .order_by("-effective_on", "-effective_at", "-pk")
    )
    if not lessons:
        return []
    enrollments: dict[int, list[Enrollment]] = defaultdict(list)
    for enrollment in Enrollment.objects.filter(group_id__in={x.group_id for x in lessons}):
        enrollments[enrollment.group_id].append(enrollment)
    marked = set(
        Attendance.objects.filter(lesson__in=lessons, archived_at__isnull=True).values_list(
            "lesson_id", "enrollment_id"
        )
    )
    rows = []
    for lesson in lessons:
        day = lesson.effective_date
        expected = [e.pk for e in enrollments[lesson.group_id] if enrollment_covers(e, day)]
        marks = sum((lesson.pk, pk) in marked for pk in expected)
        if marks < len(expected):
            rows.append(
                {
                    "lesson": lesson,
                    "group": lesson.group,
                    "marks": marks,
                    "students": len(expected),
                    # The sheet scrolls to this column (attendance-keys.js).
                    "sheet_url": f"{links.lesson_sheet_url(lesson)}#lesson-{lesson.pk}",
                }
            )
            if len(rows) == UNMARKED_LIMIT:
                break
    return rows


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
