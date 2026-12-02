"""Changes to groups, room bookings and enrollments that must not race
(SPEC §5.5, §5.9).

Every function runs in one transaction and first locks the rows the rules
it checks depend on, so two managers acting at the same moment are
serialised by the database. Locks are always taken in the project's one
order (each function takes the ones it needs, skipping the rest), so
concurrent calls cannot deadlock. The order is kept in ``plans/CONVENTIONS.md``
(«Сервисы и блокировки»); this module takes enrollment, student, group,
booking, room and teacher, ``apps.attendance.services`` the lessons and
marks, and ``apps.billing.services`` the discounts, charges and payments
between group and booking.

* ``enroll``: student (not archived), group (open, a free seat);
* ``transfer``: enrollment (still active), student, target group;
* ``leave``: enrollment;
* ``save_group``: the group itself when editing (seats not below its
  students), room and teacher (no overlapping group, no future booking of
  the room at its time);
* ``archive_group``: group (no active students);
* ``restore_group``: group, room and teacher (as ``save_group``);
* ``save_booking``: the booking itself when editing, room (no running group
  and no other booking at that time; no new or moved booking in the past);
* ``archive_booking``: booking;
* ``restore_booking``: booking, room (as ``save_booking``).

``save_group`` and ``save_booking`` read today's date once and pass it to
the overlap rules (``apps.groups.occupancy``: bookings before today block
nothing). ``restore_group`` and ``restore_booking`` go through the model's
``restore()``, whose ``validate_restore()`` hook reads the date itself
(the framework calls it without arguments), still under the locks. The room
row is the one lock groups and bookings share: whatever checks the
occupancy of a room holds it, so a group and a booking saved for the same
room at the same moment cannot both pass.

Refusals are ``ValidationError``. Where a refusal is about one field it is
keyed by the name of that model field (``student``, ``group``,
``start_date``, ``contract_number``, ``left_reason``, ``capacity``,
``room``), which the forms use for their fields too, so the message lands
next to the field. History rows are attributed to ``by``.
"""

from __future__ import annotations

import datetime
from typing import Any

from django.contrib.auth import get_user_model
from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.catalog.models import Room
from apps.core.versions import EditVersion
from apps.realtime.publish import notify_changes
from apps.realtime.topics import topic_for, topic_for_record
from apps.students.models import Student

from .events import enrollment_topics
from .models import Enrollment, EnrollmentStatus, Group, RoomBooking
from .occupancy import moves_into_the_past
from .seats import count_enrolled

ONE_DAY = datetime.timedelta(days=1)

Actor = AbstractBaseUser | None


def enroll(
    student: Student,
    group: Group,
    *,
    contract_number: str,
    start_date: datetime.date,
    textbook_given: bool = False,
    by: Actor,
) -> Enrollment:
    """Enroll ``student`` in ``group`` from their first lesson ``start_date``."""
    with transaction.atomic():
        _ensure_student_present(_lock_student(student.pk))
        locked = _lock_group(group.pk)
        _ensure_accepts_students(locked)
        enrollment = Enrollment(
            student=student,
            group=locked,
            contract_number=contract_number,
            start_date=start_date,
            textbook_given=textbook_given,
        )
        _save_new(enrollment, by)
        _enrollment_changed(enrollment, by=by)
    return enrollment


def transfer(
    enrollment: Enrollment,
    group: Group,
    *,
    start_date: datetime.date,
    contract_number: str | None = None,
    by: Actor,
    version: EditVersion | None = None,
) -> Enrollment:
    """Move the student to ``group`` from ``start_date``; returns the new enrollment.

    The current enrollment ends the day before (status "transferred"); the
    new one points back to it and keeps the contract number unless another
    is given.
    """
    with transaction.atomic():
        current = _lock_enrollment(enrollment.pk)
        if version is not None:
            version.check(current)
        _ensure_active(current)
        _ensure_student_present(_lock_student(current.student_id))
        if group.pk == current.group_id:
            raise ValidationError({"group": _("The student already studies in this group.")})
        target = _lock_group(group.pk)
        _ensure_accepts_students(target)
        if start_date <= current.start_date:
            raise ValidationError(
                {
                    "start_date": _(
                        "The first lesson in the new group must be after %(date)s, "
                        "the first lesson in the current one."
                    )
                    % {"date": f"{current.start_date:%d.%m.%Y}"}
                }
            )
        current.status = EnrollmentStatus.TRANSFERRED
        current.end_date = start_date - ONE_DAY
        current.full_clean()
        current.save_as(by)
        successor = Enrollment(
            student_id=current.student_id,
            group=target,
            contract_number=contract_number or current.contract_number,
            start_date=start_date,
            transferred_from=current,
        )
        _save_new(successor, by)
        _enrollment_changed(current, by=by)
        _enrollment_changed(successor, by=by, student=False)
    enrollment.refresh_from_db()
    return successor


def leave(
    enrollment: Enrollment,
    *,
    end_date: datetime.date,
    left_reason: str,
    by: Actor,
    version: EditVersion | None = None,
) -> Enrollment:
    """Close an active enrollment: the student left on ``end_date`` for ``left_reason``."""
    with transaction.atomic():
        current = _lock_enrollment(enrollment.pk)
        if version is not None:
            version.check(current)
        _ensure_active(current)
        current.status = EnrollmentStatus.LEFT
        current.end_date = end_date
        current.left_reason = left_reason.strip()
        current.full_clean()
        current.save_as(by)
        _enrollment_changed(current, by=by)
    enrollment.refresh_from_db()
    return current


def save_group(group: Group, *, by: Actor) -> Group:
    """Save ``group`` after re-checking, under locks, what a concurrent change could break.

    The form checks too, but only these checks are safe against another
    manager acting at the same moment: an edited group keeps a seat for each
    of its students (an enrollment locks the group too), and no other group
    takes the same room or teacher at an overlapping time.

    An edit writes the group's own fields only: the archive state comes from
    the locked row (an archived group is refused; restore it first), so a
    form loaded before someone archived the group cannot bring it back.
    """
    today = timezone.localdate()
    with transaction.atomic():
        stored, save_kwargs = _lock_for_edit(
            group, archived_message=_("The group is in the archive: restore it first.")
        )
        if stored is not None:
            enrolled = count_enrolled(stored)
            if group.capacity < enrolled:
                raise ValidationError(
                    {
                        "capacity": _("The group has %(count)s students: seats cannot be fewer.")
                        % {"count": enrolled}
                    }
                )
        _lock_schedule(group)
        group.validate_schedule(today=today)
        group.save_as(by, **save_kwargs)
    return group


def archive_group(group: Group, *, by: Actor) -> bool:
    """Archive ``group`` unless students still study in it; ``True`` if it changed."""
    with transaction.atomic():
        locked = _lock_group(group.pk)
        if count_enrolled(locked) > 0:
            raise ValidationError(
                _("Students still study in this group: transfer them or mark them as left first.")
            )
        archived = locked.archive(by=by)
    group.refresh_from_db()
    return archived


def restore_group(group: Group, *, by: Actor) -> bool:
    """Bring ``group`` back from the archive if its time slot is still free.

    ``restore()`` checks the schedule; done here with the room and teacher
    locked, a group saved for them at the same moment cannot slip in.
    """
    with transaction.atomic():
        locked = _lock_group(group.pk)
        _lock_schedule(locked)
        restored = locked.restore(by=by)
    group.refresh_from_db()
    return restored


def save_booking(booking: RoomBooking, *, by: Actor) -> RoomBooking:
    """Save ``booking`` after re-checking, with the room locked, that no running
    group and no other booking takes the room at that time.

    A new booking records ``by`` as who booked it. An edit writes the
    booking's own fields only and refuses an archived booking (restore it
    first), like ``save_group``.
    """
    today = timezone.localdate()
    with transaction.atomic():
        stored, save_kwargs = _lock_for_edit(
            booking, archived_message=_("The booking is in the archive: restore it first.")
        )
        if stored is not None:
            booking.created_by_id = stored.created_by_id  # who booked it never changes
        elif booking.created_by_id is None:
            booking.created_by = by
        if moves_into_the_past(booking, stored=stored, today=today):
            raise ValidationError({"date": _("A room cannot be booked for a past date.")})
        _lock_rows(Room, [booking.room_id])
        booking.validate_schedule(today=today)
        booking.save_as(by, **save_kwargs)
    return booking


def archive_booking(booking: RoomBooking, *, by: Actor) -> bool:
    """Archive ``booking``; ``True`` if it changed."""
    with transaction.atomic():
        archived = _lock_one(RoomBooking, booking.pk).archive(by=by)
    booking.refresh_from_db()
    return archived


def restore_booking(booking: RoomBooking, *, by: Actor) -> bool:
    """Bring ``booking`` back from the archive if the room is still free then."""
    with transaction.atomic():
        locked = _lock_one(RoomBooking, booking.pk)
        _lock_rows(Room, [locked.room_id])
        restored = locked.restore(by=by)
    booking.refresh_from_db()
    return restored


# --- helpers ---------------------------------------------------------------


@transaction.atomic
def restore_enrollment(enrollment: Enrollment, *, by: Actor) -> bool:
    """An active enrollment must still have a seat. Locks: enrollment, student, group."""
    locked = _lock_enrollment(enrollment.pk)
    if not locked.is_archived:
        return False
    if locked.is_active:
        student = _lock_student(locked.student_id)
        group = _lock_group(locked.group_id)
        _ensure_student_present(student)
        _ensure_accepts_students(group)
    restored = locked.restore(by=by)
    if restored:
        _enrollment_changed(locked, by=by)
    return restored


_NOT_EDITED = frozenset({"archived_at", "archived_by", "created_at"})


def _content_fields(model) -> list[str]:
    """The fields an edit writes: everything but the key, creation time and archive state."""
    return [
        field.name
        for field in model._meta.concrete_fields
        if not field.primary_key and field.name not in _NOT_EDITED
    ]


def _lock_rows(model, pks) -> list:
    """Lock the rows (archived ones too); evaluated at once so the lock is taken.

    Plain rows, no joins: FOR UPDATE cannot sit on a nullable outer join.
    """
    return list(model._base_manager.select_for_update().filter(pk__in=pks).order_by("pk"))


def _lock_one(model, pk):
    return model._base_manager.select_for_update().get(pk=pk)


def _lock_for_edit(record, *, archived_message: str) -> tuple[Any, dict[str, Any]]:
    """For an edit (``record.pk`` set): lock the stored row, refuse it if it is
    archived, and keep the archive state out of the write. Returns the locked
    stored row and the ``save()`` arguments of the edit; ``(None, {})`` for a
    new record.

    The archive state comes from the locked row, so a form loaded before
    someone archived the record cannot bring it back by saving.
    """
    if record.pk is None:
        return None, {}
    stored = _lock_one(type(record), record.pk)
    if stored.is_archived:
        raise ValidationError(archived_message)
    record.archived_at, record.archived_by_id = None, None
    return stored, {"update_fields": _content_fields(type(record))}


def _lock_enrollment(pk: int) -> Enrollment:
    return _lock_one(Enrollment, pk)


def _lock_student(pk: int) -> Student:
    return _lock_one(Student, pk)


def _lock_group(pk: int) -> Group:
    return _lock_one(Group, pk)


def _lock_schedule(group: Group) -> None:
    """Room, then teacher: what the overlap check of ``group`` depends on."""
    _lock_rows(Room, [group.room_id])
    _lock_rows(get_user_model(), [group.teacher_id])


def _ensure_student_present(student: Student) -> None:
    if student.is_archived:
        raise ValidationError({"student": _("The student is in the archive: restore them first.")})


def _ensure_accepts_students(group: Group) -> None:
    """Refuse an archived, finished or full group (seats counted under the lock)."""
    reason = group.enrollment_refusal(enrolled=count_enrolled(group))
    if reason is not None:
        raise ValidationError({"group": reason})


def _ensure_active(enrollment: Enrollment) -> None:
    if enrollment.is_archived or not enrollment.is_active:
        raise ValidationError(_("The student no longer studies in this group."))


def _enrollment_changed(enrollment: Enrollment, *, by: Actor, student: bool = True) -> None:
    topics = [
        topic_for(enrollment),
        topic_for_record(Group._meta.label_lower, enrollment.group_id),
    ]
    if student:
        topics.append(topic_for_record(Student._meta.label_lower, enrollment.student_id))
    topics.extend(topic for _, topic in enrollment_topics.send(sender=Enrollment))
    notify_changes(topics, by=by, kind="enrollment")


def _save_new(enrollment: Enrollment, by: Actor) -> None:
    """Validate and insert ``enrollment``.

    A concurrent duplicate that slipped past ``full_clean`` hits the
    ``enrollment_one_active_per_group`` constraint; that one becomes a
    ``ValidationError`` (checked by looking, not by parsing the database's
    message), any other integrity error is a bug and propagates.
    """
    enrollment.full_clean()
    try:
        with transaction.atomic():
            enrollment.save_as(by)
    except IntegrityError:
        duplicate = Enrollment.objects.active().filter(
            student_id=enrollment.student_id, group_id=enrollment.group_id
        )
        if duplicate.exists():
            raise ValidationError(_("The student already studies in this group.")) from None
        raise
