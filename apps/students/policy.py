"""Who sees which students, and what of them (SPEC §4, §7).

Managers, supporters and administrators see every student and their
contacts. A teacher sees only the students of their own groups, and never a
phone number. Which students those are is known to the groups app, which
depends on this one (never the reverse): it registers the rule with
``register_teacher_student_scope`` from its ``AppConfig.ready()``. Without a
rule teachers see no students (fail closed).
"""

from __future__ import annotations

from collections.abc import Callable

from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import ImproperlyConfigured
from django.db.models import QuerySet

from apps.accounts.roles import Role, can_act_as

# ``rule(teacher)`` → the students that teacher teaches (any queryset of students).
TeacherStudentScope = Callable[[AbstractBaseUser], QuerySet]

_teacher_student_scope: TeacherStudentScope | None = None


def register_teacher_student_scope(rule: TeacherStudentScope) -> None:
    """Set the one rule naming a teacher's students.

    Registering the same rule again is a no-op (``ready()`` may run twice);
    a different rule is refused, so no app can silently widen what teachers see.
    """
    global _teacher_student_scope
    if _teacher_student_scope is not None and _teacher_student_scope is not rule:
        raise ImproperlyConfigured(
            f"A teacher student scope is already registered ({_teacher_student_scope!r})."
        )
    _teacher_student_scope = rule


def reset_teacher_student_scope() -> TeacherStudentScope | None:
    """Forget the registered rule and return it (for tests: put it back afterwards)."""
    global _teacher_student_scope
    previous, _teacher_student_scope = _teacher_student_scope, None
    return previous


def visible_students(queryset: QuerySet, user: AbstractBaseUser) -> QuerySet:
    """The students of ``queryset`` that ``user`` may reach; ``none()`` for strangers.

    A teacher's rule is applied as ``pk__in``: it can only narrow
    ``queryset`` and never duplicates its rows, whatever it joins.
    """
    if can_act_as(user, Role.MANAGER, Role.SUPPORTER):
        return queryset
    if can_act_as(user, Role.TEACHER) and _teacher_student_scope is not None:
        allowed = _teacher_student_scope(user)
        if allowed.model is not queryset.model:
            raise ImproperlyConfigured(
                f"The teacher student scope returned {allowed.model.__name__} rows, "
                f"not {queryset.model.__name__}."
            )
        return queryset.filter(pk__in=allowed.values("pk"))
    return queryset.none()


def can_see_contacts(user: AbstractBaseUser) -> bool:
    """Phone numbers of students and parents: everyone but teachers (SPEC §4)."""
    return can_act_as(user, Role.MANAGER, Role.SUPPORTER)
