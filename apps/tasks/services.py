"""Changes to tasks and the contact log, each in one transaction.

Locks: a task changes under ``select_for_update`` of its own row only — it is
the last link of the lock order in ``plans/CONVENTIONS.md`` (after
``application``) and never locks a student, group or application, which it
only points to. Logging an interaction locks nothing: it inserts one row (and
maybe a follow-up task). Edits compare the form's ``record_version`` with the
locked row, so a second editor does not silently overwrite the first.
Bulk creation locks only the author's user row, before checking for retries.
Realtime notices go out after commit (``realtime.task_changed``).
"""

from __future__ import annotations

import datetime
from collections import Counter
from collections.abc import Sequence

from django.contrib.auth import get_user_model
from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count
from django.utils import timezone
from django.utils.translation import gettext as _
from simple_history.utils import bulk_create_with_history

from apps.accounts.roles import can_act_as
from apps.core.versions import EditVersion
from apps.realtime.publish import notify_changed
from apps.realtime.topics import topic_for
from apps.students.models import Student
from apps.waitlist.models import Application

from . import policy, realtime
from .models import Interaction, Task, TaskStatus

FOLLOW_UP_TITLE_LENGTH = 200


def _lock(task: Task) -> Task:
    return Task.all_objects.select_for_update().get(pk=task.pk)


def _check(version: EditVersion | None, locked: Task) -> None:
    if version is not None and version.value:
        version.check(locked)


def _ensure_may_change(user: AbstractBaseUser, task: Task) -> None:
    if not policy.can_change_task(user, task):
        raise PermissionDenied


def _ensure_assignee_allowed(user: AbstractBaseUser, task: Task, previous: Task | None) -> None:
    """Only managers and administrators give a task to someone else; keeping the
    current assignee on an edit is always allowed."""
    if policy.can_assign_others(user) or task.assignee_id == user.pk:
        return
    if previous is not None and task.assignee_id == previous.assignee_id:
        return
    raise ValidationError({"assignee": _("You can assign tasks only to yourself.")})


def save_task(task: Task, *, by: AbstractBaseUser, version: EditVersion | None = None) -> Task:
    """Create ``task`` (``by`` becomes its author) or save the edited one."""
    with transaction.atomic():
        previous = None
        if task.pk is not None:
            previous = _lock(task)
            if previous.is_archived:
                raise ValidationError(_("The task is in the archive: restore it first."))
            _ensure_may_change(by, previous)
            _check(version, previous)
            task.created_by_id = previous.created_by_id
            task.status, task.result = previous.status, previous.result
            task.done_at, task.done_by_id = previous.done_at, previous.done_by_id
        else:
            task.created_by = by
            task.status = TaskStatus.OPEN
        _ensure_assignee_allowed(by, task, previous)
        task.full_clean()
        task.save_as(by)
        realtime.task_changed(task, by=by, previous=previous)
    return task


@transaction.atomic
def create_tasks_for(
    records: Sequence[Student] | Sequence[Application], *, template_task_fields: dict, by
) -> int:
    """Create tasks for rows already scoped by their source list.

    Identical open tasks by the same author today count toward the batch,
    including their multiplicity when multiple absences refer to one student.
    """
    if not can_act_as(by, *policy.TASK_ROLES):
        raise PermissionDenied
    if not records:
        return 0

    template = Task(**template_task_fields, created_by=by)
    _ensure_assignee_allowed(by, template, None)
    template.full_clean()
    fields = {
        "title": template.title,
        "description": template.description,
        "assignee_id": template.assignee_id,
        "due_date": template.due_date,
        "due_time": template.due_time,
    }
    link = "student_id" if isinstance(records[0], Student) else "application_id"
    requested = Counter(record.pk for record in records)
    # Serialise retries without blocking foreign keys to the author.
    get_user_model().objects.select_for_update(no_key=True).only("pk").get(pk=by.pk)
    existing = (
        Task.objects.filter(
            **fields,
            **{f"{link}__in": requested},
            created_by=by,
            created_at__date=timezone.localdate(),
            status=TaskStatus.OPEN,
        )
        .order_by()
        .values_list(link)
        .annotate(total=Count("pk"))
    )
    requested.subtract(dict(existing))
    tasks = [
        Task(**fields, **{link: pk}, created_by=by)
        for pk, count in requested.items()
        for index in range(count)
    ]
    if tasks:
        bulk_create_with_history(tasks, Task, default_user=by)
        realtime.tasks_created(tasks, by=by)
    return len(tasks)


def close_task(
    task: Task, *, by: AbstractBaseUser, result: str, version: EditVersion | None = None
) -> Task:
    """Mark an open task done with what was done (``result`` is required)."""
    with transaction.atomic():
        locked = _lock(task)
        _ensure_may_change(by, locked)
        _check(version, locked)
        if locked.is_archived or locked.status != TaskStatus.OPEN:
            raise ValidationError(_("The task is not open."))
        locked.status = TaskStatus.DONE
        locked.result = (result or "").strip()
        locked.done_at = timezone.now()
        locked.done_by = by
        locked.full_clean()
        locked.save_as(by)
        realtime.task_changed(locked, by=by)
    return locked


def reopen_task(task: Task, *, by: AbstractBaseUser, version: EditVersion | None = None) -> Task:
    """Open a done task again; its last result stays in the history."""
    with transaction.atomic():
        locked = _lock(task)
        _ensure_may_change(by, locked)
        _check(version, locked)
        if locked.is_archived or locked.status != TaskStatus.DONE:
            raise ValidationError(_("The task is not completed."))
        locked.status = TaskStatus.OPEN
        locked.done_at = None
        locked.done_by = None
        locked.save_as(by)
        realtime.task_changed(locked, by=by)
    return locked


def archive_task(task: Task, *, by: AbstractBaseUser, version: EditVersion | None = None) -> bool:
    with transaction.atomic():
        locked = _lock(task)
        _ensure_may_change(by, locked)
        _check(version, locked)
        archived = locked.archive(by=by)
        if archived:
            realtime.task_changed(locked, by=by)
    return archived


def restore_task(task: Task, *, by: AbstractBaseUser, version: EditVersion | None = None) -> bool:
    with transaction.atomic():
        locked = _lock(task)
        _check(version, locked)
        restored = locked.restore(by=by)
        if restored:
            realtime.task_changed(locked, by=by)
    return restored


def _feed_changed(student: Student, application: Application | None, *, by) -> None:
    notify_changed(topic_for(student, namespace="interactions.student"), by=by, kind="interaction")
    if application is not None:
        notify_changed(
            topic_for(application, namespace="interactions.application"),
            by=by,
            kind="interaction",
        )


def log_interaction(
    *,
    actor: AbstractBaseUser,
    student: Student,
    application: Application | None = None,
    kind: str,
    direction: str,
    at: datetime.datetime,
    summary: str,
    next_step: str = "",
    followup_due_date: datetime.date | None = None,
) -> Interaction:
    """Record a contact with a student or a parent; with ``followup_due_date``
    also a task for ``actor`` about the student («Перезвонить 05.12»)."""
    if not policy.can_log_interaction(actor):
        raise PermissionDenied
    with transaction.atomic():
        entry = Interaction(
            student=student,
            application=application,
            kind=kind,
            direction=direction,
            at=at,
            summary=(summary or "").strip(),
            next_step=(next_step or "").strip(),
            author=actor,
        )
        entry.full_clean()
        if followup_due_date is not None:
            # The next step becomes the task's title, so it must be there and fit.
            if not entry.next_step:
                raise ValidationError({"next_step": _("Describe the next step for the task.")})
            if len(entry.next_step) > FOLLOW_UP_TITLE_LENGTH:
                raise ValidationError(
                    {
                        "next_step": _(
                            "Keep the next step under %(count)d characters to make it a task."
                        )
                        % {"count": FOLLOW_UP_TITLE_LENGTH}
                    }
                )
        entry.save_as(actor)
        if followup_due_date is not None:
            save_task(
                Task(
                    title=entry.next_step,
                    description=entry.summary,
                    assignee=actor,
                    due_date=followup_due_date,
                    student=student,
                ),
                by=actor,
            )
        _feed_changed(student, application, by=actor)
    return entry


def archive_interaction(entry: Interaction, *, by: AbstractBaseUser) -> bool:
    """Move a contact-log entry to the archive (its author or an administrator)."""
    if not policy.can_archive_interaction(by, entry):
        raise PermissionDenied
    with transaction.atomic():
        locked = Interaction.all_objects.select_for_update().get(pk=entry.pk)
        archived = locked.archive(by=by)
        if archived:
            _feed_changed(locked.student, locked.application, by=by)
    return archived
