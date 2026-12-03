"""Changes to lessons and attendance that must not race (SPEC §5.6, §5.4.1).

Every function runs in one transaction and first locks the rows its rules
depend on. The whole project takes locks in one order (each function takes
the ones it needs, skipping the rest), so concurrent calls cannot deadlock::

    enrollment → student → group → lesson → attendance → discount → charge
    → payment → booking → room → teacher

(kept in ``plans/CONVENTIONS.md``). The attendance services take
``enrollment``, ``group``, ``lesson`` and ``attendance`` only;
``apps.billing.services`` takes discounts, charges and payments, and
``apps.groups.services`` the rest.

Lessons of one group are always locked after the group, and a set of
lessons in ``pk`` order. Whoever changes which lessons of a month take place
holds the group lock, so the billable flags (``billing.assign_billability``)
are recomputed from a stable set.

* ``open_month``: group (not archived), the month's lessons;
* ``cancel_lesson``: group (not archived), the month's lessons, the
  lesson's attendance marks (archived: a cancelled lesson has no marks, and
  returning it to the plan does not bring them back);
* ``reschedule_lesson`` / ``replan_lesson``: group (not archived), the
  month's lessons, then the lesson's marks. The new day must lie within the
  course, not be another lesson day of the group, and leave the room and the
  teacher free (``_ensure_slot_free``, Q-12). Marks whose enrollment does not
  cover the new day are removed (archived) and counted in the result. The
  enrollments are read, not locked: their lock comes first in the order,
  before the group, so taking it here could deadlock. A race with a
  concurrent backdated leave can only leave a mark outside the student's
  dates, which the sheet shows greyed with «Clear» (Q-11);
* ``set_attendance``: enrollment, group (not archived), lesson (not
  cancelled), the mark itself;
* ``mark_rest_present``: the group's enrollments by pk, group, lesson,
  then existing marks by pk.

Refusals are ``ValidationError`` keyed by the model field they are about
(``group``, ``lesson``, ``enrollment``, ``status``, ``rescheduled_to_date``),
which the forms use for their fields too. History rows are attributed to
``by``.
"""

from __future__ import annotations

import calendar
import datetime
from typing import NamedTuple

from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.core.versions import EditVersion
from apps.groups import occupancy
from apps.groups.models import Enrollment, Group, RoomBooking
from apps.groups.weekdays import from_mask

from .billing import assign_billability
from .models import Attendance, AttendanceStatus, Lesson, LessonStatus, enrollment_covers
from .realtime import absence_changed, attendance_changed

Actor = AbstractBaseUser | None


class LessonChange(NamedTuple):
    """What a change of a lesson's status did: the lesson, and how many
    attendance marks it removed (archived)."""

    lesson: Lesson
    removed_marks: int


ONE_DAY = datetime.timedelta(days=1)


def month_dates_for_group(group: Group, *, year: int, month: int) -> list[datetime.date]:
    """Scheduled dates of ``group`` in ``(year, month)`` within its course dates."""
    weekdays = set(from_mask(group.weekdays))
    _, last_day = calendar.monthrange(year, month)
    start = max(datetime.date(year, month, 1), group.start_date)
    end = datetime.date(year, month, last_day)
    if group.end_date is not None:
        end = min(end, group.end_date)
    dates: list[datetime.date] = []
    day = start
    while day <= end:
        if day.weekday() in weekdays:
            dates.append(day)
        day += ONE_DAY
    return dates


def open_month(group: Group, *, year: int, month: int, by: Actor) -> list[Lesson]:
    """Create the lessons of ``group`` in ``(year, month)`` that do not exist yet.

    Locks: group, then the month's lessons. Returns the new lessons; the
    billable flags of the whole month are recomputed.
    """
    with transaction.atomic():
        locked_group = _lock_open_group(group.pk)
        dates = month_dates_for_group(locked_group, year=year, month=month)
        if not dates:
            raise ValidationError(
                {"billing_month": _("There are no scheduled lessons for this group in this month.")}
            )
        billing_month = datetime.date(year, month, 1)
        month_lessons = _lock_month_lessons(locked_group, billing_month)
        taken = set(
            Lesson.objects.filter(group=locked_group, date__in=dates).values_list("date", flat=True)
        )
        taken.update(
            Lesson.objects.filter(
                group=locked_group,
                status=LessonStatus.RESCHEDULED,
                rescheduled_to_date__in=dates,
            ).values_list("rescheduled_to_date", flat=True)
        )
        created = [
            Lesson(
                group=locked_group,
                date=day,
                start_time=locked_group.start_time,
                duration_minutes=locked_group.duration_minutes,
                status=LessonStatus.PLANNED,
                billing_month=billing_month,
            )
            for day in dates
            if day not in taken
        ]
        changed = assign_billability([*month_lessons, *created])
        for lesson in created:
            lesson.full_clean()
            lesson.save_as(by)
        for lesson in month_lessons:
            if lesson in changed:
                lesson.save_as(by)
        if created or changed:
            attendance_changed(group.pk, by=by)
    return created


def cancel_lesson(lesson: Lesson, *, by: Actor) -> LessonChange:
    """Cancel ``lesson``; all its attendance marks are removed (archived).

    Locks: group, the month's lessons, the lesson's marks.
    """
    with transaction.atomic():
        locked, month_lessons = _lock_lesson_with_month(lesson)
        _transition(locked, LessonStatus.CANCELLED)
        _save_with_month(locked, month_lessons, by)
        marks = Attendance.objects.select_for_update().filter(lesson=locked).order_by("pk")
        removed = sum(mark.archive(by=by) for mark in marks)
        attendance_changed(locked.group_id, by=by)
    return LessonChange(locked, removed)


def reschedule_lesson(
    lesson: Lesson,
    *,
    rescheduled_to_date: datetime.date,
    rescheduled_to_time: datetime.time | None = None,
    by: Actor,
    version: EditVersion | None = None,
) -> LessonChange:
    """Move ``lesson`` to another day (and time). It stays in its billing month.

    The day lies within the course (``Lesson.clean``) and is not another
    lesson day of the group. Marks of students who did not study in the
    group on the new day are removed; the result counts them.
    Locks: group, the month's lessons, the lesson's marks.
    """
    with transaction.atomic():
        locked, month_lessons = _lock_lesson_with_month(lesson)
        if version is not None:
            version.check(locked)
        _transition(locked, LessonStatus.RESCHEDULED)
        locked.rescheduled_to_date = rescheduled_to_date
        locked.rescheduled_to_time = rescheduled_to_time
        _ensure_day_free(locked)
        _ensure_slot_free(locked)
        _save_with_month(locked, month_lessons, by)
        removed = _archive_uncovered_marks(locked, by)
        attendance_changed(locked.group_id, by=by)
    return LessonChange(locked, removed)


def replan_lesson(lesson: Lesson, *, by: Actor) -> LessonChange:
    """Return a cancelled or rescheduled ``lesson`` to its planned day and time.

    Marks removed by a cancellation stay removed: attendance is marked
    again. Marks of students the planned day is outside the dates of are
    removed; the result counts them. Refused when another lesson of the
    group was moved onto the planned day meanwhile.
    Locks: group, the month's lessons, the lesson's marks.
    """
    with transaction.atomic():
        locked, month_lessons = _lock_lesson_with_month(lesson)
        _transition(locked, LessonStatus.PLANNED)
        _ensure_day_free(locked)
        _ensure_slot_free(locked)
        _save_with_month(locked, month_lessons, by)
        removed = _archive_uncovered_marks(locked, by)
        attendance_changed(locked.group_id, by=by)
    return LessonChange(locked, removed)


def _ensure_slot_free(lesson: Lesson) -> None:
    """Refuse the lesson's new (effective) slot if the room or the teacher is
    taken at that time: another group or booking of the room, another moved
    lesson of the room or the teacher, the teacher's other group (whose lesson
    on that day is not cancelled), or another room occupant (a catch-up).

    Q-12: a move onto a busy room or teacher is refused, not warned. Runs
    under the group lock the caller holds; the checks are the shared ones of
    ``apps.groups.occupancy`` plus the ``Lesson`` rows this app knows. A slot
    ending after midnight is not checked by the single-day rules.
    """
    group = lesson.group
    start = datetime.datetime.combine(lesson.effective_date, lesson.effective_time)
    end = start + datetime.timedelta(minutes=lesson.duration_minutes)
    if end.date() != start.date():
        return
    slot = RoomBooking(
        room_id=group.room_id, date=start.date(), start_time=start.time(), end_time=end.time()
    )
    today = timezone.localdate()
    messages = [
        occupancy.room_taken_message(other)
        for other in occupancy.groups_clashing_with_booking(slot, today=today)
        if other.pk != group.pk
    ]
    messages += [
        _("The room is already booked at this time: %(booking)s.") % {"booking": booking}
        for booking in occupancy.bookings_clashing_with_booking(slot, today=today)
    ]
    messages += occupancy.other_occupant_messages(
        group.room, today=today, date=start.date(), start_time=start.time(), end_time=end.time()
    )
    messages += _rescheduled_lesson_clashes(lesson, start, end)
    messages += _teacher_group_clashes(lesson, start, end, today=today)
    if messages:
        raise ValidationError({"rescheduled_to_date": messages})


def _rescheduled_lesson_clashes(
    lesson: Lesson, start: datetime.datetime, end: datetime.datetime
) -> list[str]:
    """Other groups' lessons moved onto this time (same room or same teacher)."""
    others = (
        Lesson.objects.filter(status=LessonStatus.RESCHEDULED)
        .exclude(pk=lesson.pk)
        .exclude(group_id=lesson.group_id)
        .filter(rescheduled_to_date=start.date())
        .filter(
            Q(group__room_id=lesson.group.room_id) | Q(group__teacher_id=lesson.group.teacher_id)
        )
        .select_related("group")
        .order_by("pk")
    )
    clashes = []
    for other in others:
        other_start = datetime.datetime.combine(other.effective_date, other.effective_time)
        other_end = other_start + datetime.timedelta(minutes=other.duration_minutes)
        if start < other_end and other_start < end:
            clashes.append(
                _("A moved lesson of %(group)s takes this time.") % {"group": other.group}
            )
    return clashes


def _teacher_group_clashes(
    lesson: Lesson, start: datetime.datetime, end: datetime.datetime, *, today: datetime.date
) -> list[str]:
    """The teacher's other groups at this time; a group whose lesson on this
    day is cancelled does not occupy the teacher (Q-12)."""
    group = lesson.group
    slot = RoomBooking(
        room_id=group.room_id, date=start.date(), start_time=start.time(), end_time=end.time()
    )
    others = [
        other
        for other in occupancy.teacher_groups_clashing_with_booking(
            slot, group.teacher_id, today=today
        )
        if other.pk != group.pk
    ]
    cancelled = set(
        Lesson.objects.filter(
            group_id__in=[other.pk for other in others],
            date=start.date(),
            status=LessonStatus.CANCELLED,
        ).values_list("group_id", flat=True)
    )
    return [
        _("The teacher has group “%(group)s” at this time.") % {"group": other}
        for other in others
        if other.pk not in cancelled
    ]


def set_attendance(
    lesson: Lesson,
    enrollment: Enrollment,
    *,
    status: AttendanceStatus | None,
    by: Actor,
) -> Attendance | None:
    """Set the mark of ``enrollment`` at ``lesson`` to ``status``; ``None`` clears it.

    Idempotent: setting the status a mark already has changes nothing.
    Locks: enrollment, group (not archived), lesson (not cancelled), the mark.
    A mark is set only on a day the enrollment covers (``enrollment_covers``).
    """
    with transaction.atomic():
        locked_enrollment, locked_lesson = _lock_mark_context(enrollment.pk, lesson.pk)
        mark = (
            Attendance.objects.select_for_update()
            .filter(lesson=locked_lesson, enrollment=locked_enrollment)
            .first()
        )
        missed = (AttendanceStatus.ABSENT, AttendanceStatus.EXCUSED)
        was_missed = mark is not None and mark.status in missed
        student_id = locked_enrollment.student_id
        if status is None:
            if mark is not None:
                mark.archive(by=by)
                attendance_changed(locked_lesson.group_id, by=by)
                if was_missed:
                    absence_changed.send(sender=Attendance, student_id=student_id, by=by)
            return None
        _require_coverage(locked_enrollment, locked_lesson)
        if mark is None:
            mark = Attendance(lesson=locked_lesson, enrollment=locked_enrollment, status=status)
        elif mark.status == status:
            return mark
        else:
            mark.status = status
        _save_mark(mark, by=by)
        attendance_changed(locked_lesson.group_id, by=by)
        if was_missed or status in missed:
            absence_changed.send(sender=Attendance, student_id=student_id, by=by)
    return mark


@transaction.atomic
def mark_rest_present(lesson: Lesson, *, by: Actor) -> int:
    """Mark the empty cells of one lesson and return the number created."""
    enrollments = list(
        Enrollment.all_objects.select_for_update().filter(group_id=lesson.group_id).order_by("pk")
    )
    locked_lesson = _lock_markable_lesson(lesson.group_id, lesson.pk)
    marked_ids = set(
        Attendance.objects.select_for_update()
        .filter(lesson=locked_lesson)
        .order_by("pk")
        .values_list("enrollment_id", flat=True)
    )
    count = 0
    day = locked_lesson.effective_date
    for enrollment in enrollments:
        if enrollment.pk in marked_ids or not enrollment_covers(enrollment, day):
            continue
        mark = Attendance(
            lesson=locked_lesson, enrollment=enrollment, status=AttendanceStatus.PRESENT
        )
        _save_mark(mark, by=by)
        count += 1
    if count:
        attendance_changed(locked_lesson.group_id, by=by)
    return count


@transaction.atomic
def restore_attendance(mark: Attendance, *, by: Actor) -> bool:
    """Restore a mark only when it can still be entered on the current lesson."""
    enrollment, lesson = _lock_mark_context(mark.enrollment_id, mark.lesson_id)
    locked = Attendance.all_objects.select_for_update().get(pk=mark.pk)
    if not locked.is_archived:
        return False
    _require_coverage(enrollment, lesson)
    changed = locked.restore(by=by)
    if changed:
        attendance_changed(lesson.group_id, by=by)
        if locked.status in (AttendanceStatus.ABSENT, AttendanceStatus.EXCUSED):
            absence_changed.send(sender=Attendance, student_id=enrollment.student_id, by=by)
    return changed


@transaction.atomic
def restore_lesson(lesson: Lesson, *, by: Actor) -> bool:
    """Restore under the group and month locks, then rank the billable lessons."""
    group = _lock_open_group(lesson.group_id)
    locked_month = list(
        Lesson.all_objects.select_for_update()
        .filter(group=group, billing_month=lesson.billing_month)
        .filter(Q(archived_at__isnull=True) | Q(pk=lesson.pk))
        .order_by("pk")
    )
    locked = next((row for row in locked_month if row.pk == lesson.pk), None)
    if locked is None or not locked.is_archived:
        return False
    if locked.status != LessonStatus.CANCELLED:
        _ensure_day_free(locked)
    locked.restore(by=by)
    for changed in assign_billability(locked_month):
        changed.save_as(by, update_fields=["is_billable", "updated_at"])
    attendance_changed(group.pk, by=by)
    return True


# --- helpers ----------------------------------------------------------------


def _lock_mark_context(enrollment_pk: int, lesson_pk: int) -> tuple[Enrollment, Lesson]:
    enrollment = Enrollment.all_objects.select_for_update().get(pk=enrollment_pk)
    return enrollment, _lock_markable_lesson(enrollment.group_id, lesson_pk)


def _lock_markable_lesson(group_pk: int, lesson_pk: int) -> Lesson:
    _lock_open_group(group_pk)
    lesson = Lesson.all_objects.select_for_update().get(pk=lesson_pk)
    if lesson.group_id != group_pk:
        raise ValidationError({"enrollment": _("The enrollment belongs to another group.")})
    if not lesson.accepts_attendance:
        raise ValidationError({"lesson": _("Cannot mark attendance for a cancelled lesson.")})
    return lesson


def _save_mark(mark: Attendance, *, by: Actor) -> None:
    mark.full_clean()
    mark.save_as(by)


def _require_coverage(enrollment: Enrollment, lesson: Lesson) -> None:
    if not enrollment_covers(enrollment, lesson.effective_date):
        raise ValidationError(
            {"enrollment": _("The student did not study in the group on this day.")}
        )


def _lock_open_group(pk: int) -> Group:
    group = Group.all_objects.select_for_update().get(pk=pk)
    if group.is_archived:
        raise ValidationError({"group": _("The group is in the archive: its lessons are closed.")})
    return group


def _lock_month_lessons(group: Group, billing_month: datetime.date) -> list[Lesson]:
    return list(
        Lesson.objects.select_for_update()
        .filter(group=group, billing_month=billing_month)
        .order_by("pk")
    )


def _lock_lesson_with_month(lesson: Lesson) -> tuple[Lesson, list[Lesson]]:
    """Lock the group, then every lesson of ``lesson``'s billing month (it
    included); returns the locked ``lesson`` and the month's lessons."""
    stored = Lesson.objects.filter(pk=lesson.pk).values("group_id", "billing_month").first()
    if stored is None:
        raise ValidationError({"lesson": _("The lesson is in the archive.")})
    group = _lock_open_group(stored["group_id"])
    month_lessons = _lock_month_lessons(group, stored["billing_month"])
    locked = next((row for row in month_lessons if row.pk == lesson.pk), None)
    if locked is None:  # moved to another month between the read and the lock
        raise ValidationError({"lesson": _("The lesson changed meanwhile: try again.")})
    return locked, month_lessons


def _transition(lesson: Lesson, status: LessonStatus) -> None:
    """Move ``lesson`` to ``status`` if ``LESSON_TRANSITIONS`` allows it."""
    if status not in lesson.allowed_statuses:
        raise ValidationError(
            {
                "status": _("A lesson that is “%(current)s” cannot become “%(new)s”.")
                % {
                    "current": lesson.get_status_display(),
                    "new": LessonStatus(status).label,
                }
            }
        )
    lesson.status = status
    if status != LessonStatus.RESCHEDULED:
        lesson.rescheduled_to_date = None
        lesson.rescheduled_to_time = None


def _ensure_day_free(lesson: Lesson) -> None:
    """Refuse a day on which another lesson of the group takes place."""
    taken = (
        Lesson.objects.filter(group_id=lesson.group_id)
        .exclude(pk=lesson.pk)
        .exclude(status=LessonStatus.CANCELLED)
        .with_effective_date()
        .filter(effective_on=lesson.effective_date)
        .exists()
    )
    if taken:
        raise ValidationError(
            {
                "rescheduled_to_date": _("The group already has a lesson on %(date)s.")
                % {"date": f"{lesson.effective_date:%d.%m.%Y}"}
            }
        )


def _archive_uncovered_marks(lesson: Lesson, by: Actor) -> int:
    """Remove (archive) the marks of ``lesson`` whose enrollment does not cover
    the day it now takes place (``enrollment_covers``, ASSUMPTION(Q-07));
    returns how many. The marks are locked; the enrollments only read (see
    the module docstring)."""
    marks = list(Attendance.objects.select_for_update().filter(lesson=lesson).order_by("pk"))
    enrollments = Enrollment.all_objects.in_bulk([mark.enrollment_id for mark in marks])
    removed = 0
    for mark in marks:
        if not enrollment_covers(enrollments[mark.enrollment_id], lesson.effective_date):
            removed += mark.archive(by=by)
    return removed


def _save_with_month(lesson: Lesson, month_lessons: list[Lesson], by: Actor) -> None:
    """Validate and save the changed ``lesson`` (one history row), then the
    other lessons of its month whose billable flag the change moved."""
    lesson.full_clean()
    changed = assign_billability(month_lessons)
    lesson.save_as(by)
    for other in changed:
        if other is not lesson:
            other.save_as(by)
