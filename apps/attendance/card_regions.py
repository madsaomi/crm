"""Card regions registered on Group and Student by ``AttendanceConfig.ready``."""

from __future__ import annotations

from django.contrib.auth.base_user import AbstractBaseUser
from django.urls import reverse
from django.utils import timezone

from apps.groups.models import Group
from apps.groups.policy import visible_groups
from apps.students.models import Student
from apps.ui.card_regions import RegionContent

from .models import Attendance, AttendanceStatus, Lesson, LessonStatus
from .policy import (
    can_manage_lessons,
    can_view_any_attendance,
    can_view_group_attendance,
    lesson_withheld_fields,
)
from .views import sheet_url

# The student card lists this many of the latest marks (and says so).
RECENT_MARKS = 12


def group_attendance_region(group: Group, user: AbstractBaseUser) -> RegionContent | None:
    """This month's lessons of the group, a link to the sheet, and the
    history of this month's lessons (not the whole course: it would flood the card)."""
    if not can_view_group_attendance(user, group):
        return None
    month = timezone.localdate().replace(day=1)
    lessons = list(Lesson.all_objects.filter(group=group).for_month(month.year, month.month))
    current = [lesson for lesson in lessons if not lesson.is_archived]
    return RegionContent(
        context={
            "month": month,
            "lessons_count": len(current),
            "planned_count": sum(1 for x in current if x.status == LessonStatus.PLANNED),
            "rescheduled_count": sum(1 for x in current if x.status == LessonStatus.RESCHEDULED),
            "cancelled_count": sum(1 for x in current if x.status == LessonStatus.CANCELLED),
            "sheet_url": sheet_url(group.pk, month),
            "open_month_url": (
                reverse("attendance:group_attendance_open_month", args=[group.pk])
                if can_manage_lessons(user, group)
                else None
            ),
        },
        history_records=lessons,
        withheld_fields=lesson_withheld_fields(user),
    )


def student_attendance_region(student: Student, user: AbstractBaseUser) -> RegionContent | None:
    """The student's latest marks in groups ``user`` may see; their changes join
    the card's history."""
    if not can_view_any_attendance(user):
        return None
    allowed_groups = visible_groups(Group.all_objects.all(), user)
    in_scope = {"enrollment__student": student, "lesson__group__in": allowed_groups}
    marks = list(
        Attendance.objects.filter(**in_scope)
        .select_related("lesson", "lesson__group", "lesson__group__level", "lesson__group__teacher")
        .order_by("-lesson__date", "-pk")[:RECENT_MARKS]
    )
    # Removed marks are archived: their changes stay in the card's history.
    history_marks = list(
        Attendance.all_objects.filter(**in_scope)
        .select_related("lesson")
        .order_by("-lesson__date", "-pk")[:RECENT_MARKS]
    )
    counts = {
        status: sum(1 for mark in marks if mark.status == status)
        for status in AttendanceStatus.values
    }
    return RegionContent(
        context={"marks": marks, "counts": counts, "recent_limit": RECENT_MARKS},
        history_records=history_marks,
    )
