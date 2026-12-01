"""Archiving a student, with rules other apps add.

``students`` knows nothing about groups, so a higher app that keeps something
alive for a student (an active enrollment) registers a guard with
``register_archive_guard`` from its ``AppConfig.ready()``. The guard raises
``ValidationError`` to refuse. The student row is locked first, so a
concurrent enrollment (which locks the student too) cannot slip in between
the check and the archive.
"""

from __future__ import annotations

from collections.abc import Callable

from django.contrib.auth.base_user import AbstractBaseUser
from django.db import transaction

from .models import Student

ArchiveGuard = Callable[[Student], None]

_guards: list[ArchiveGuard] = []


def register_archive_guard(guard: ArchiveGuard) -> None:
    """Add a rule that may refuse archiving a student (raise ``ValidationError``)."""
    if guard not in _guards:
        _guards.append(guard)


def archive_student(student: Student, *, by: AbstractBaseUser | None) -> bool:
    """Archive ``student`` unless a registered guard refuses; ``False`` if
    already archived."""
    with transaction.atomic():
        locked = Student.all_objects.select_for_update().get(pk=student.pk)
        if locked.is_archived:
            return False
        for guard in _guards:
            guard(locked)
        return locked.archive(by=by)
