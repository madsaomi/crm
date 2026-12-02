"""Changes to applications that must not race (SPEC §5.3, §6.1).

Every function runs in one transaction and locks the rows its rules depend on
in the project's one lock order (``plans/CONVENTIONS.md``). An application is
locked **after** the rows of the chain it refers to:

``enrollment → student → contract → group → lesson → attendance → discount →
charge → payment → booking → room → teacher → application``

* ``save_application``: the student (not archived), then the application.
* ``archive_application`` / ``restore_application``: the application.
* ``mark_enrolled``: the application. It runs **inside the transaction of
  ``apps.groups.services.enroll``**, called by the enrollment listener, while
  the enrollment and its group are still locked; the application is locked
  last, after them. It sets the status to "enrolled" and keeps that
  enrollment; nothing else about the application changes.

Refusals are ``ValidationError`` keyed by the model field they are about
(``student``, ``status``, ...), or without a key when they are about the
record as a whole. History rows are attributed to ``by``.
"""

from __future__ import annotations

import datetime

from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext as _

from apps.core.versions import EditVersion
from apps.groups.models import Enrollment
from apps.students.models import Student

from .models import ACTIVE_STATUSES, Application, ApplicationStatus
from .realtime import application_changed

Actor = AbstractBaseUser | None


def save_application(application: Application, *, by: Actor) -> Application:
    """Save a new or edited application after checking it under the locks.

    An edit cannot bring an archived application back (restore it first); the
    student must not be archived. Locks: the student(s) of the stored and the
    submitted row (by pk), then the application.
    """
    student_ids = {application.student_id}
    if application.pk is not None:
        stored_student = (
            Application._base_manager.filter(pk=application.pk)
            .values_list("student_id", flat=True)
            .first()
        )
        if stored_student is None:
            raise ValidationError(_("The application no longer exists."))
        student_ids.add(stored_student)
    with transaction.atomic():
        locked_students = {student.pk: student for student in _lock_rows(Student, student_ids)}
        student = locked_students.get(application.student_id)
        if student is not None and student.is_archived:
            raise ValidationError(
                {"student": _("The student is in the archive: restore them first.")}
            )
        if application.pk is not None:
            stored = _lock_one(Application, application.pk)
            if stored.is_archived:
                raise ValidationError(_("The application is in the archive: restore it first."))
            application.archived_at, application.archived_by_id = None, None
        application.full_clean()
        application.save_as(by)
        application_changed(application, by=by)
    return application


def archive_application(application: Application, *, by: Actor) -> bool:
    """Move the application to the archive; ``True`` if it changed."""
    with transaction.atomic():
        archived = _lock_one(Application, application.pk).archive(by=by)
        if archived:
            application_changed(application, by=by)
    application.refresh_from_db()
    return archived


def restore_application(application: Application, *, by: Actor) -> bool:
    """Bring an archived application back; ``True`` if it changed."""
    with transaction.atomic():
        restored = _lock_one(Application, application.pk).restore(by=by)
        if restored:
            application_changed(application, by=by)
    application.refresh_from_db()
    return restored


def mark_enrolled(application: Application, enrollment: Enrollment, *, by: Actor) -> Application:
    """Record that the student was enrolled from ``application`` (SPEC §5.5).

    Called by ``apps.waitlist.hooks`` from an enrollment listener, inside the
    transaction of ``apps.groups.services.enroll`` and while the enrollment
    and its group are still locked, so ``groups`` never imports this app. Only
    an application that is still being worked on (``ACTIVE_STATUSES``) and is
    about the direction of the enrolled group becomes enrolled; a declined,
    postponed or already enrolled application is refused, and the link of an
    enrolled one is never overwritten. Calling it again with the same
    enrollment is a no-op. Locks: the application, last in the order of
    ``plans/CONVENTIONS.md``.
    """
    with transaction.atomic():
        locked = _lock_one(Application, application.pk)
        if locked.is_archived:
            raise ValidationError(_("The application is in the archive: restore it first."))
        if enrollment.student_id != locked.student_id:
            raise ValidationError(_("The enrollment belongs to another student."))
        if locked.status == ApplicationStatus.ENROLLED and locked.enrollment_id == enrollment.pk:
            return locked
        if locked.status not in ACTIVE_STATUSES:
            raise ValidationError(
                {"status": _("Only an application still being worked on can be enrolled.")}
            )
        if enrollment.group.direction_id != locked.direction_id:
            raise ValidationError(
                {"enrollment": _("The group is in another direction than the application.")}
            )
        locked.status = ApplicationStatus.ENROLLED
        locked.enrollment = enrollment
        locked.full_clean()
        locked.save_as(by)
        application_changed(locked, by=by)
    application.refresh_from_db()
    return locked


# Statuses the board (task 21) may move an application to. «Enrolled» comes only
# from an enrollment (``mark_enrolled``); an enrolled application stays as it is.
BOARD_STATUSES = (
    ApplicationStatus.NEW,
    ApplicationStatus.TESTED,
    ApplicationStatus.WAITING,
    ApplicationStatus.POSTPONED,
    ApplicationStatus.DECLINED,
)
NEEDS_REASON = (ApplicationStatus.POSTPONED, ApplicationStatus.DECLINED)


def change_status(
    application: Application,
    *,
    status: str,
    by: Actor,
    reason: str = "",
    contact_after: datetime.date | None = None,
    version: EditVersion | None = None,
) -> Application:
    """Move an application to another stage of the board (SPEC §5.3).

    A refusal and a postponement need a reason, a postponement also the date to
    call back (the model's rules). «Enrolled» is never set here and an enrolled
    application cannot be moved (S9-07). Locks: the application only — the last
    link of the order in ``plans/CONVENTIONS.md``.
    """
    if status not in BOARD_STATUSES:
        raise ValidationError({"status": _("An application cannot be moved there.")})
    with transaction.atomic():
        locked = _lock_one(Application, application.pk)
        if version is not None and version.value:
            version.check(locked)
        if locked.is_archived:
            raise ValidationError(_("The application is in the archive: restore it first."))
        if locked.status == ApplicationStatus.ENROLLED:
            raise ValidationError({"status": _("An enrolled application cannot be moved.")})
        if locked.status == status and status not in NEEDS_REASON:
            return locked
        locked.status = status
        locked.status_reason = reason if status in NEEDS_REASON else ""
        locked.contact_after = contact_after if status == ApplicationStatus.POSTPONED else None
        locked.full_clean()
        locked.save_as(by)
        application_changed(locked, by=by)
    return locked


# --- helpers ----------------------------------------------------------------


def _lock_rows(model, pks) -> list:
    """Lock the rows (archived ones too) in pk order; evaluated so the lock is taken."""
    return list(model._base_manager.select_for_update().filter(pk__in=pks).order_by("pk"))


def _lock_one(model, pk):
    return model._base_manager.select_for_update().get(pk=pk)
