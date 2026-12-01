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
* ``update_catchup``: a planned catch-up moved to another slot (date, time,
  room, supporter); the same occupancy rules under the same room/supporter
  locks, excluding the catch-up itself. Only a planned catch-up can be edited.
* ``mark_catchup`` / ``cancel_catchup``: the catch-up row (a live, planned /
  cancellable one).
* ``archive_catchup`` / ``restore_catchup``: the catch-up row. Restoring a
  live catch-up re-checks its marks are still unclaimed, under the project's
  lock order (attendance marks, then the catch-up).
* ``catchup_clash_messages``: the checker registered with
  ``apps.groups.occupancy`` so that saving a group or a booking refuses to sit
  on a future catch-up.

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
from django.db.models.functions import ExtractIsoWeekDay
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.accounts.models import User
from apps.accounts.roles import Role
from apps.attendance.models import Attendance, AttendanceStatus, LessonStatus
from apps.attendance.realtime import attendance_changed
from apps.catalog.models import Room
from apps.core.versions import EditVersion
from apps.groups import occupancy
from apps.groups.models import Enrollment, EnrollmentStatus, RoomBooking
from apps.groups.timespans import MINUTES_PER_DAY, minutes_of, spans_overlap
from apps.groups.weekdays import from_mask
from apps.students.models import Student

from .models import CatchUp, CatchUpStatus
from .realtime import catchup_changed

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
        locked_supporter = _lock_user(supporter.pk)
        _validate_supporter(locked_supporter)
        _check_occupancy(room, locked_supporter, date, start_time, duration_minutes, today=today)
        catchup = CatchUp(
            student=locked_student,
            enrollment=enrollment,
            supporter=locked_supporter,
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
        catchup_changed(catchup, by=by)
    return catchup


def update_catchup(
    catchup: CatchUp,
    *,
    date: datetime.date,
    start_time: datetime.time,
    duration_minutes: int,
    room: Room,
    supporter: User,
    reason: str = "",
    note: str = "",
    by: Actor,
    version: EditVersion | None = None,
) -> CatchUp:
    """Move a planned catch-up to another slot (date, time, room, supporter).

    The same occupancy rules as ``create_catchup`` run under the same room and
    supporter locks, with the catch-up itself excluded from the overlap check
    (it is the row being moved). Only a planned catch-up can be edited; the
    student and the missed marks stay as they are.
    """
    today = timezone.localdate()
    with transaction.atomic():
        locked = _lock_catchup(catchup.pk)
        if version is not None:
            version.check(locked)
        if locked.is_archived:
            raise ValidationError(_("The catch-up is in the archive."))
        if locked.status != CatchUpStatus.PLANNED:
            raise ValidationError({"status": _("Only a planned catch-up can be edited.")})
        locked_room = _lock_room(room.pk)
        locked_supporter = _lock_user(supporter.pk)
        _validate_supporter(locked_supporter)
        _check_occupancy(
            locked_room,
            locked_supporter,
            date,
            start_time,
            duration_minutes,
            today=today,
            exclude_pk=locked.pk,
        )
        locked.date = date
        locked.start_time = start_time
        locked.duration_minutes = duration_minutes
        locked.room = locked_room
        locked.supporter = locked_supporter
        locked.reason = (reason or "").strip()
        locked.note = note
        if not locked.missed.exists() and not locked.reason:
            raise ValidationError({"reason": _("Say why the student needs a catch-up.")})
        locked.full_clean()
        locked.save_as(by)
        catchup_changed(locked, by=by)
    return locked


def mark_catchup(
    catchup: CatchUp, *, status: CatchUpStatus, by: Actor, version: EditVersion | None = None
) -> CatchUp:
    """Record the result of a planned catch-up: done, or the student did not come.

    The result may be recorded before the catch-up's date (a supporter marking
    ahead); no date is checked here.
    """
    with transaction.atomic():
        locked = _lock_catchup(catchup.pk)
        if version is not None:
            version.check(locked)
        if locked.is_archived:
            raise ValidationError(_("The catch-up is in the archive."))
        if locked.status != CatchUpStatus.PLANNED:
            raise ValidationError({"status": _("Only a planned catch-up can be marked.")})
        locked.status = status
        locked.full_clean()
        locked.save_as(by)
        catchup_changed(locked, by=by)
        if status == CatchUpStatus.DONE:
            _notify_groups(locked, by=by)
    return locked


def cancel_catchup(catchup: CatchUp, *, reason: str, by: Actor) -> CatchUp:
    """Cancel a catch-up; ``reason`` is required, and its absences are freed
    (they return to the queue). A done or no-show catch-up can be cancelled
    too (not only a planned one); a cancelled catch-up cannot be cancelled
    again."""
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
        catchup_changed(locked, by=by)
        _notify_groups(locked, by=by)
    return locked


def archive_catchup(catchup: CatchUp, *, by: Actor) -> bool:
    """Move a catch-up entered by mistake to the archive; ``True`` if it changed."""
    with transaction.atomic():
        locked = _lock_catchup(catchup.pk)
        changed = locked.archive(by=by)
        if changed:
            catchup_changed(locked, by=by)
            _notify_groups(locked, by=by)
        return changed


def restore_catchup(catchup: CatchUp, *, by: Actor) -> bool:
    """Bring an archived catch-up back (administrators). A live catch-up
    (planned, done or no-show — ``_LIVE``) is restored only while none of its
    marks has been claimed by another catch-up meanwhile; the marks are locked
    before the catch-up (attendance → catch-up, the project's lock order) so
    the check cannot race with a concurrent scheduling."""
    with transaction.atomic():
        missed_pks = list(catchup.missed.values_list("pk", flat=True))
        _lock_marks(missed_pks)
        locked = _lock_catchup(catchup.pk)
        if not locked.is_archived:
            return False
        if locked.status in _LIVE:
            _ensure_marks_free(locked)
        restored = locked.restore(by=by)
        if restored:
            catchup_changed(locked, by=by)
            _notify_groups(locked, by=by)
        return restored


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


def _notify_groups(catchup: CatchUp, *, by: Actor) -> None:
    """Publish the sheet change for each group whose lesson the catch-up
    covers, so the «Worked off» badge appears or leaves live (Q-21). Called
    under the catch-up's lock, before the transaction commits."""
    group_ids = set(catchup.missed.values_list("lesson__group_id", flat=True))
    for group_id in group_ids:
        attendance_changed(group_id, by=by)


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
    """The catch-up's enrollment: the one given (must belong to ``student`` and
    be the one the marks come from), else the single enrollment all the marks
    share."""
    if enrollment is not None:
        if enrollment.student_id != student.pk:
            raise ValidationError({"enrollment": _("The enrollment belongs to another student.")})
        mark_enrollment_ids = {mark.enrollment_id for mark in marks}
        if mark_enrollment_ids - {enrollment.pk}:
            raise ValidationError(
                {"enrollment": _("The enrollment is not the one the missed lessons belong to.")}
            )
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
    exclude_pk: int | None = None,
) -> None:
    """Refuse a catch-up whose room or supporter is taken at that time.

    A catch-up for a past date is history: it neither blocks nor is blocked.
    A catch-up that would end after midnight is refused by the model's own
    rule, so it is not checked here (the shared rules are single-day). The
    room rules are the shared ones of ``apps.groups.occupancy`` (groups and
    bookings), plus the other live catch-ups in the room; the supporter may
    not run two catch-ups at once. ``exclude_pk`` keeps the catch-up being
    edited out of its own overlap check.
    """
    if date < today:
        return
    start_minute = minutes_of(start_time)
    end_minute = start_minute + duration_minutes
    if end_minute > MINUTES_PER_DAY:  # ends after midnight: no single-day check
        return
    end_time = datetime.time(end_minute // 60 % 24, end_minute % 60)
    slot = RoomBooking(room_id=room.pk, date=date, start_time=start_time, end_time=end_time)
    messages = [
        occupancy.room_taken_message(group)
        for group in occupancy.groups_clashing_with_booking(slot, today=today)
    ]
    messages += [
        _("The room is already booked at this time: %(booking)s.") % {"booking": booking}
        for booking in occupancy.bookings_clashing_with_booking(slot, today=today)
    ]
    others = CatchUp.objects.filter(room=room, date=date, status__in=_LIVE)
    if exclude_pk is not None:
        others = others.exclude(pk=exclude_pk)
    messages += [
        _("The room is taken by another catch-up: %(other)s.") % {"other": other}
        for other in others
        if spans_overlap(start_minute, end_minute, other.start_minute, other.end_minute)
    ]
    if messages:
        raise ValidationError({"room": messages})
    busy = CatchUp.objects.filter(supporter=supporter, date=date, status__in=_LIVE)
    if exclude_pk is not None:
        busy = busy.exclude(pk=exclude_pk)
    overlaps = [
        other
        for other in busy
        if spans_overlap(start_minute, end_minute, other.start_minute, other.end_minute)
    ]
    if overlaps:
        raise ValidationError({"supporter": _("The supporter is busy at this time.")})


def _validate_supporter(supporter: User) -> None:
    """The supporter must be an active staff member with the supporter role."""
    if not supporter.is_active or supporter.role != Role.SUPPORTER:
        raise ValidationError(
            {"supporter": _("Choose an active staff member with the supporter role.")}
        )


def catchup_clash_messages(
    *,
    room: Room,
    today: datetime.date,
    date: datetime.date | None = None,
    weekdays: int | None = None,
    start_date: datetime.date | None = None,
    end_date: datetime.date | None = None,
    start_time: datetime.time | None = None,
    end_time: datetime.time | None = None,
) -> list[str]:
    """The live catch-ups (planned, done, no-show) from ``today`` on that take
    ``room`` at the proposed slot — as refusal messages.

    Registered with ``apps.groups.occupancy.register_room_occupancy_checker``
    so that saving a group (weekly: ``weekdays``/``start_date``/``end_date``)
    or a booking (``date``) refuses to sit on a future catch-up. Past catch-ups
    block nothing, like past bookings.
    """
    if room is None or start_time is None or end_time is None:
        return []
    if date is None and weekdays is None:
        return []
    start_minute = minutes_of(start_time)
    end_minute = minutes_of(end_time)
    queryset = CatchUp.objects.filter(room=room, status__in=_LIVE, date__gte=today)
    if date is not None:
        queryset = queryset.filter(date=date)
    else:
        if start_date is not None:
            queryset = queryset.filter(date__gte=max(today, start_date))
        if end_date is not None:
            queryset = queryset.filter(date__lte=end_date)
        iso_weekdays = [day + 1 for day in from_mask(weekdays)]
        queryset = queryset.annotate(iso_weekday=ExtractIsoWeekDay("date")).filter(
            iso_weekday__in=iso_weekdays
        )
    return [
        _("A catch-up takes the room at this time: %(catchup)s.") % {"catchup": catchup}
        for catchup in queryset.select_related("student")
        if spans_overlap(start_minute, end_minute, catchup.start_minute, catchup.end_minute)
    ]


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
