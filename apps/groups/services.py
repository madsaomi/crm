"""Changes to groups and enrollments that must not race (SPEC §5.5, §5.9).

Every function runs in one transaction and first locks the rows the rules
it checks depend on, so two managers acting at the same moment are
serialised by the database. Locks are always taken in this order (each
function takes the ones it needs, skipping the rest), so concurrent calls
cannot deadlock::

    enrollment → student → group → room → teacher

* ``enroll``: student (not archived), group (open, a free seat);
* ``transfer``: enrollment (still active), student, target group;
* ``leave``: enrollment;
* ``save_group``: the group itself when editing (seats not below its
  students), room and teacher (no overlapping schedule);
* ``archive_group``: group (no active students);
* ``restore_group``: group, room and teacher (no overlapping schedule).

Refusals are ``ValidationError``. Where a refusal is about one field it is
keyed by the name of that model field (``student``, ``group``,
``start_date``, ``contract_number``, ``left_reason``, ``capacity``), which
the forms use for their fields too, so the message lands next to the field.
History rows are attributed to ``by``.
"""

from __future__ import annotations

import datetime

from django.contrib.auth import get_user_model
from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils.translation import gettext as _

from apps.catalog.models import Room
from apps.students.models import Student

from .models import Enrollment, EnrollmentStatus, Group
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
    return enrollment


def transfer(
    enrollment: Enrollment,
    group: Group,
    *,
    start_date: datetime.date,
    contract_number: str | None = None,
    by: Actor,
) -> Enrollment:
    """Move the student to ``group`` from ``start_date``; returns the new enrollment.

    The current enrollment ends the day before (status "transferred"); the
    new one points back to it and keeps the contract number unless another
    is given.
    """
    with transaction.atomic():
        current = _lock_enrollment(enrollment.pk)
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
    enrollment.refresh_from_db()
    return successor


def leave(
    enrollment: Enrollment, *, end_date: datetime.date, left_reason: str, by: Actor
) -> Enrollment:
    """Close an active enrollment: the student left on ``end_date`` for ``left_reason``."""
    with transaction.atomic():
        current = _lock_enrollment(enrollment.pk)
        _ensure_active(current)
        current.status = EnrollmentStatus.LEFT
        current.end_date = end_date
        current.left_reason = left_reason.strip()
        current.full_clean()
        current.save_as(by)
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
    with transaction.atomic():
        save_kwargs = {}
        if group.pk is not None:
            locked = _lock_group(group.pk)
            if locked.is_archived:
                raise ValidationError(_("The group is in the archive: restore it first."))
            enrolled = count_enrolled(locked)
            if group.capacity < enrolled:
                raise ValidationError(
                    {
                        "capacity": _("The group has %(count)s students: seats cannot be fewer.")
                        % {"count": enrolled}
                    }
                )
            group.archived_at, group.archived_by_id = None, None
            save_kwargs["update_fields"] = _content_fields(Group)
        _lock_schedule(group)
        group.validate_schedule()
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


# --- helpers ---------------------------------------------------------------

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
