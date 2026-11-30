"""Transactional services for lessons and attendance (SPEC §5.6, §5.4.1).

Lock order extends ``apps.groups.services``:
``enrollment -> student -> group -> lesson -> attendance``.
"""

from __future__ import annotations

import calendar
import datetime

from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext as _

from apps.groups.models import Enrollment, Group
from apps.groups.weekdays import from_mask

from .models import Attendance, Lesson, LessonStatus

Actor = AbstractBaseUser | None

BILLABLE_LESSONS_PER_MONTH = 12


def month_dates_for_group(group: Group, *, year: int, month: int) -> list[datetime.date]:
    """Scheduled dates of ``group`` in ``(year, month)`` within its course dates."""
    weekdays = set(from_mask(group.weekdays))
    _, last_day = calendar.monthrange(year, month)
    start = max(datetime.date(year, month, 1), group.start_date)
    end = datetime.date(year, month, last_day)
    if group.end_date is not None:
        end = min(end, group.end_date)
    if start > end:
        return []
    dates: list[datetime.date] = []
    cur = start
    one_day = datetime.timedelta(days=1)
    while cur <= end:
        if cur.weekday() in weekdays:
            dates.append(cur)
        cur += one_day
    return dates


def open_month(group: Group, *, year: int, month: int, by: Actor) -> list[Lesson]:
    """Generate lessons for ``group`` in ``(year, month)`` (up to 12 billable)."""
    with transaction.atomic():
        locked_group = Group.all_objects.select_for_update().filter(pk=group.pk).first()
        if locked_group is None or locked_group.is_archived:
            raise ValidationError({"group": _("An archived group cannot have lessons opened.")})

        dates = month_dates_for_group(locked_group, year=year, month=month)
        if not dates:
            raise ValidationError(
                {"month": _("There are no scheduled lessons for this group in this month.")}
            )

        billing_month = datetime.date(year, month, 1)
        existing_lessons = list(
            Lesson.objects.select_for_update().filter(group=locked_group, date__in=dates)
        )
        existing_by_date = {lesson.date: lesson for lesson in existing_lessons}
        billable_count = Lesson.objects.filter(
            group=locked_group, billing_month=billing_month, is_billable=True
        ).count()

        created: list[Lesson] = []
        for lesson_date in dates:
            if lesson_date in existing_by_date:
                continue
            # ASSUMPTION(Q-04): all scheduled dates in the month are created so
            # attendance can be marked on every class day; only the first 12
            # per billing month are billable (SPEC §5.8).
            is_billable = billable_count < BILLABLE_LESSONS_PER_MONTH
            if is_billable:
                billable_count += 1
            lesson = Lesson(
                group=locked_group,
                date=lesson_date,
                start_time=locked_group.start_time,
                duration_minutes=locked_group.duration_minutes,
                status=LessonStatus.PLANNED,
                billing_month=billing_month,
                is_billable=is_billable,
            )
            lesson.full_clean()
            lesson.save_as(by)
            created.append(lesson)
    return created


def cancel_lesson(lesson: Lesson, *, by: Actor) -> Lesson:
    """Mark ``lesson`` as cancelled."""
    with transaction.atomic():
        locked = Lesson.objects.select_for_update().get(pk=lesson.pk)
        locked.status = LessonStatus.CANCELLED
        locked.rescheduled_to_date = None
        locked.rescheduled_to_time = None
        locked.full_clean()
        locked.save_as(by)
    return locked


def reschedule_lesson(
    lesson: Lesson,
    *,
    to_date: datetime.date,
    to_time: datetime.time | None = None,
    by: Actor,
) -> Lesson:
    """Reschedule ``lesson`` to ``to_date`` (and optionally ``to_time``)."""
    with transaction.atomic():
        locked = Lesson.objects.select_for_update().get(pk=lesson.pk)
        locked.status = LessonStatus.RESCHEDULED
        locked.rescheduled_to_date = to_date
        locked.rescheduled_to_time = to_time
        locked.full_clean()
        locked.save_as(by)
    return locked


def restore_lesson_planned(lesson: Lesson, *, by: Actor) -> Lesson:
    """Return a cancelled or rescheduled ``lesson`` back to planned."""
    with transaction.atomic():
        locked = Lesson.objects.select_for_update().get(pk=lesson.pk)
        locked.status = LessonStatus.PLANNED
        locked.rescheduled_to_date = None
        locked.rescheduled_to_time = None
        locked.full_clean()
        locked.save_as(by)
    return locked


def mark_attendance(
    lesson: Lesson,
    enrollment: Enrollment,
    *,
    status: str,
    note: str = "",
    by: Actor,
) -> Attendance:
    """Create or update an attendance mark for ``enrollment`` at ``lesson``."""
    with transaction.atomic():
        locked_enrollment = Enrollment.objects.select_for_update().get(pk=enrollment.pk)
        locked_lesson = Lesson.objects.select_for_update().get(pk=lesson.pk)

        if locked_lesson.status == LessonStatus.CANCELLED:
            raise ValidationError({"status": _("Cannot mark attendance for a cancelled lesson.")})
        if locked_enrollment.group_id != locked_lesson.group_id:
            raise ValidationError({"enrollment": _("The enrollment belongs to another group.")})

        attendance = (
            Attendance.objects.select_for_update()
            .filter(lesson=locked_lesson, enrollment=locked_enrollment)
            .first()
        )
        if attendance is None:
            attendance = Attendance(
                lesson=locked_lesson,
                enrollment=locked_enrollment,
                status=status,
                note=note,
            )
        else:
            attendance.status = status
            attendance.note = note
        attendance.full_clean()
        attendance.save_as(by)
    return attendance


def clear_attendance(lesson: Lesson, enrollment: Enrollment, *, by: Actor) -> bool:
    """Archive an existing attendance mark if present."""
    with transaction.atomic():
        attendance = (
            Attendance.objects.select_for_update()
            .filter(lesson=lesson, enrollment=enrollment)
            .first()
        )
        if attendance is None:
            return False
        attendance.archive(by=by)
    return True
