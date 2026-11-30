"""Card regions registered on Group and Student by ``AttendanceConfig.ready``."""

from __future__ import annotations

import datetime

from django.contrib.auth.base_user import AbstractBaseUser
from django.urls import reverse
from django.utils import timezone

from apps.groups.models import Group
from apps.groups.policy import visible_groups
from apps.students.models import Student
from apps.ui.card_regions import RegionContent

from .models import Attendance, AttendanceStatus, Lesson, LessonStatus
from .policy import can_manage_lessons, can_view_attendance


def group_attendance_region(group: Group, user: AbstractBaseUser) -> RegionContent | None:
    """Summary of the group's lessons for the current month + link to the sheet."""
    if not can_view_attendance(user, group):
        return None
    today = timezone.localdate()
    month_str = f"{today.year:04d}-{today.month:02d}"
    lessons = list(
        Lesson.objects.filter(group=group, date__year=today.year, date__month=today.month).order_by(
            "date"
        )
    )
    planned_count = sum(1 for lesson in lessons if lesson.status != LessonStatus.CANCELLED)
    cancelled_count = sum(1 for lesson in lessons if lesson.status == LessonStatus.CANCELLED)
    sheet_base = reverse("attendance:group_attendance", args=[group.pk])
    return RegionContent(
        context={
            "group": group,
            "month_str": month_str,
            "month_label": f"{today:%m.%Y}",
            "lessons_count": len(lessons),
            "planned_count": planned_count,
            "cancelled_count": cancelled_count,
            "sheet_url": f"{sheet_base}?month={month_str}",
            "open_month_url": (
                reverse("attendance:open_month", args=[group.pk])
                if can_manage_lessons(user) and not group.is_archived
                else None
            ),
        },
        history_records=list(Lesson.all_objects.filter(group=group)),
    )


def student_attendance_region(student: Student, user: AbstractBaseUser) -> RegionContent | None:
    """Recent attendance marks for ``student``, scoped to groups ``user`` can see."""
    if not can_view_attendance(user):
        return None
    allowed_groups = visible_groups(Group.all_objects.all(), user)
    marks = list(
        Attendance.objects.filter(
            enrollment__student=student,
            lesson__group__in=allowed_groups,
        )
        .select_related("lesson", "lesson__group", "lesson__group__level", "lesson__group__teacher")
        .order_by("-lesson__date", "-pk")[:12]
    )
    counts = {
        "present": sum(1 for m in marks if m.status == AttendanceStatus.PRESENT),
        "absent": sum(1 for m in marks if m.status == AttendanceStatus.ABSENT),
        "excused": sum(1 for m in marks if m.status == AttendanceStatus.EXCUSED),
    }
    return RegionContent(
        context={
            "marks": marks,
            "counts": counts,
            "today": datetime.date.today(),
        },
    )
