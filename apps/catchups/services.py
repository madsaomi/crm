"""Changes to catch-ups that must not race (SPEC §5.7).

Every function runs in one transaction and locks the rows its rules depend on
in the project's one lock order, so concurrent calls cannot deadlock. The
catch-up sits right after attendance in the chain (it claims attendance
marks):

    enrollment → student → group → lesson → attendance → catchup → discount
    → charge → payment → booking → room → teacher

(kept in ``plans/CONVENTIONS.md``). The catch-up services take:

* ``create_catchup``: student (not archived), the missed attendance marks
  (they must be «not present»/«excused», belong to the student, on a live
  lesson, by an active enrollment, and unclaimed), the room, the supporter.
  The room and supporter are locked so two catch-ups for the same room or the
  same supporter at the same moment are serialised; under those locks the
  occupancy rules of ``apps.groups.occupancy`` (groups and bookings) and the
  catch-up's own overlaps (other planned catch-ups in the room, the
  supporter's other catch-ups) are checked. A catch-up for a past date is
  history: it neither blocks nor is blocked (as a past booking). Enrollments,
  lessons and groups are read, never locked.
* ``mark_catchup`` / ``cancel_catchup``: the catch-up row (a live, planned /
  cancellable one).
* ``archive_catchup`` / ``restore_catchup``: the catch-up row. Restoring a
  planned catch-up re-checks its marks are still unclaimed.

Refusals are ``ValidationError`` keyed by the model field they are about
(``student``, ``enrollment``, ``missed``, ``room``, ``supporter``,
``reason``, ``cancel_reason``), which the forms use for their fields too.
History rows are attributed to ``by``.
"""

from __future__ import annotations

import datetime
from collections.abc import Sequence

from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.accounts.models import User
from apps.attendance.models import Attendance, AttendanceStatus, LessonStatus
from apps.catalog.models import Room
from apps.groups import occupancy
from apps.groups.models import Enrollment, EnrollmentStatus, RoomBooking
from apps.groups.timespans import spans_overlap
from apps.students.models import Student

from .models import CatchUp, CatchUpStatus

Actor = AbstractBaseUser | None

# A catch-up that still holds its absences (cancelled is not among them).
_LIVE = (CatchUpStatus.PLANNED, CatchUpStatus.DONE, CatchUpStatus.NO_SHOW)


def create_catchup(
    student: Student,
    *,
    missed: Sequence[Attendance],
    enrollment: Enrollment | None = None,
    date: datetime.date,
    start_time: datetime.time,
    duration_minutes: int,
    room: Room,
    supporter: User,
    reason: str = "",
    note: str = "",
    by: Actor,
) -> CatchUp:
    """Schedule a catch-up for ``student``.

    ``missed`` are the absences it makes up for; empty means a student falling
    behind, and then ``reason`` is required. ``enrollment`` is normally left
    empty and derived from the marks (their single enrollment); when given, it
    must belong to ``student``. Locks: student, the missed marks, the room,
    the supporter.
    """
    today = timezone.localdate()
    with transaction.atomic():
        locked_student = _lock_student(student.pk)
        if locked_student.is_archived:
            raise ValidationError({"student": _("The student is in the archive.")})
        marks = _lock_marks([mark.pk for mark in missed])
        _validate_marks(marks, locked_student)
        enrollment = _resolve_enrollment(enrollment, marks, student)
        _lock_room(room.pk)
        _lock_user(supporter.pk)
        _check_occupancy(room, supporter, date, start_time, duration_minutes, today=today)
        catchup = CatchUp(
            student=locked_student,
            enrollment=enrollment,
            supporter=supporter,
            date=date,
            start_time=start_time,
            duration_minutes=duration_minutes,
            room=room,
            status=CatchUpStatus.PLANNED,
            reason=(reason or "").strip(),
            note=note,
        )
        if not marks and not catchup.reason:
            raise ValidationError({"reason": _("Say why the student needs a catch-up.")})
        catchup.full_clean()
        catchup.save_as(by)
        catchup.missed.set(marks)
    return catchup


def mark_catchup(catchup: CatchUp, *, status: CatchUpStatus, by: Actor) -> CatchUp:
    """Record the result of a planned catch-up: done, or the student did not come."""
    with transaction.atomic():
        locked = _lock_catchup(catchup.pk)
        if locked.is_archived:
            raise ValidationError(_("The catch-up is in the archive."))
        if locked.status != CatchUpStatus.PLANNED:
            raise ValidationError({"status": _("Only a planned catch-up can be marked.")})
        locked.status = status
        locked.full_clean()
        locked.save_as(by)
    return locked


def cancel_catchup(catchup: CatchUp, *, reason: str, by: Actor) -> CatchUp:
    """Cancel a catch-up; ``reason`` is required, and its absences are freed
    (they return to the queue). A cancelled catch-up cannot be cancelled again."""
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"cancel_reason": _("Say why the catch-up is cancelled.")})
    with transaction.atomic():
        locked = _lock_catchup(catchup.pk)
        if locked.is_archived:
            raise ValidationError(_("The catch-up is in the archive."))
        if locked.status == CatchUpStatus.CANCELLED:
            raise ValidationError(_("The catch-up is already cancelled."))
        locked.status = CatchUpStatus.CANCELLED
        locked.cancel_reason = reason
        locked.full_clean()
        locked.save_as(by)
    return locked


def archive_catchup(catchup: CatchUp, *, by: Actor) -> bool:
    """Move a catch-up entered by mistake to the archive; ``True`` if it changed."""
    with transaction.atomic():
        return _lock_catchup(catchup.pk).archive(by=by)


def restore_catchup(catchup: CatchUp, *, by: Actor) -> bool:
    """Bring an archived catch-up back (administrators). A planned catch-up is
    restored only while none of its marks has been claimed by another catch-up
    meanwhile."""
    with transaction.atomic():
        locked = _lock_catchup(catchup.pk)
        if not locked.is_archived:
            return False
        if locked.status == CatchUpStatus.PLANNED:
            _ensure_marks_free(locked)
        return locked.restore(by=by)


# --- helpers ---------------------------------------------------------------


def _lock_student(pk: int) -> Student:
    return Student.all_objects.select_for_update().get(pk=pk)


def _lock_marks(pks: Sequence[int]) -> list[Attendance]:
    return list(
        Attendance.all_objects.select_for_update()
        .select_related("lesson", "enrollment")
        .filter(pk__in=pks)
        .order_by("pk")
    )


def _lock_room(pk: int) -> Room:
    return Room.all_objects.select_for_update().get(pk=pk)


def _lock_user(pk: int) -> User:
    return User.objects.select_for_update().get(pk=pk)


def _lock_catchup(pk: int) -> CatchUp:
    return CatchUp.all_objects.select_for_update().get(pk=pk)


def _validate_marks(marks: list[Attendance], student: Student) -> None:
    """Each mark must be a live absence of ``student``, and none claimed yet."""
    for mark in marks:
        if mark.is_archived:
            raise ValidationError({"missed": _("A missed mark is no longer there.")})
        if mark.status not in (AttendanceStatus.ABSENT, AttendanceStatus.EXCUSED):
            raise ValidationError(
                {"missed": _("Only «not present» and «excused» marks need a catch-up.")}
            )
        if mark.enrollment.student_id != student.pk:
            raise ValidationError({"missed": _("Choose only this student's marks.")})
        if mark.enrollment.is_archived or mark.enrollment.status != EnrollmentStatus.ACTIVE:
            raise ValidationError({"missed": _("The student no longer studies there.")})
        if mark.lesson.is_archived or mark.lesson.status == LessonStatus.CANCELLED:
            raise ValidationError({"missed": _("The lesson no longer takes place.")})
    pks = [mark.pk for mark in marks]
    if pks and CatchUp.objects.filter(status__in=_LIVE).filter(missed__in=pks).exists():
        raise ValidationError({"missed": _("A missed lesson already has a catch-up.")})


def _resolve_enrollment(
    enrollment: Enrollment | None, marks: list[Attendance], student: Student
) -> Enrollment | None:
    """The catch-up's enrollment: the one given (must belong to ``student``), else
    the single enrollment all the marks share."""
    if enrollment is not None:
        if enrollment.student_id != student.pk:
            raise ValidationError({"enrollment": _("The enrollment belongs to another student.")})
        return enrollment
    enrollment_ids = {mark.enrollment_id for mark in marks}
    if len(enrollment_ids) == 1:
        return marks[0].enrollment
    return None


def _check_occupancy(
    room: Room,
    supporter: User,
    date: datetime.date,
    start_time: datetime.time,
    duration_minutes: int,
    *,
    today: datetime.date,
) -> None:
    """Refuse a catch-up whose room or supporter is taken at that time.

    A catch-up for a past date is history: it neither blocks nor is blocked.
    The room rules are the shared ones of ``apps.groups.occupancy`` (groups
    and bookings), plus the other planned catch-ups in the room; the supporter
    may not run two catch-ups at once. ASSUMPTION(Q-12) does not apply here:
    the catch-up is refused, not warned.
    """
    if date < today:
        return
    start_minute = start_time.hour * 60 + start_time.minute
    end_minute = start_minute + duration_minutes
    end = datetime.datetime.combine(date, start_time) + datetime.timedelta(minutes=duration_minutes)
    if end.date() != date:  # spans midnight: the shared rules do not apply
        return
    slot = RoomBooking(room_id=room.pk, date=date, start_time=start_time, end_time=end.time())
    messages = [
        occupancy.room_taken_message(group)
        for group in occupancy.groups_clashing_with_booking(slot, today=today)
    ]
    messages += [
        _("The room is already booked at this time: %(booking)s.") % {"booking": booking}
        for booking in occupancy.bookings_clashing_with_booking(slot, today=today)
    ]
    others = list(CatchUp.objects.filter(room=room, date=date, status=CatchUpStatus.PLANNED))
    messages += [
        _("The room is taken by another catch-up: %(other)s.") % {"other": other}
        for other in others
        if spans_overlap(start_minute, end_minute, other.start_minute, other.end_minute)
    ]
    if messages:
        raise ValidationError({"room": messages})
    busy = [
        other
        for other in CatchUp.objects.filter(
            supporter=supporter, date=date, status=CatchUpStatus.PLANNED
        )
        if spans_overlap(start_minute, end_minute, other.start_minute, other.end_minute)
    ]
    if busy:
        raise ValidationError({"supporter": _("The supporter is busy at this time.")})


def _ensure_marks_free(catchup: CatchUp) -> None:
    """Refuse restoring ``catchup`` if another live catch-up took its marks."""
    taken = (
        CatchUp.objects.filter(status__in=_LIVE)
        .filter(missed__in=catchup.missed.all())
        .exclude(pk=catchup.pk)
        .exists()
    )
    if taken:
        raise ValidationError(
            _("A missed lesson already has another catch-up: restore that one instead.")
        )
