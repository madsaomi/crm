"""Who sees which groups and students, and what of them (SPEC §4, §7).

``visible_groups`` is the one place that scopes groups to a user. The group
screens use it as their ``scope_queryset``; ``teacher_students`` (a
teacher's students, registered with the students app) and later steps
(attendance) narrow their rows through it too, so the rule cannot drift.
``history_withheld_fields`` is the one place naming what a reader may not
see in the history of groups and enrollments (prices, contract numbers).
"""

from __future__ import annotations

from collections.abc import Iterable

from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import ValidationError
from django.db.models import Model, QuerySet
from django.utils.translation import gettext as _

from apps.accounts.roles import Role, can_act_as, can_handle_money, user_role
from apps.students.models import Student

from .models import Enrollment, Group


def visible_groups(queryset: QuerySet, user: AbstractBaseUser) -> QuerySet:
    """Managers, supporters and administrators: every group; teachers: their own.

    Fails closed: any other user gets no groups.
    """
    if can_act_as(user, Role.MANAGER, Role.SUPPORTER):
        return queryset
    if can_act_as(user, Role.TEACHER):
        return queryset.filter(teacher=user)
    return queryset.none()


def openable_group_ids(group_ids: Iterable[int], user: AbstractBaseUser) -> set[int]:
    """Which of ``group_ids`` ``user`` may open (their cards), in one query.

    Screens that show groups beyond the reader's scope (the schedule grid
    shows every group to everyone) link only these.
    """
    groups = visible_groups(Group.all_objects.filter(pk__in=list(group_ids)), user)
    return set(groups.values_list("pk", flat=True))


def visible_enrollments(queryset: QuerySet, user: AbstractBaseUser) -> QuerySet:
    return queryset.filter(group__in=visible_groups(Group.all_objects.all(), user))


def is_teacher(user: AbstractBaseUser) -> bool:
    """Whether ``user`` has the teacher role (administrators do not count).

    Screens that offer "only my groups" offer it to teachers: their own groups
    are ``visible_groups`` for them.
    """
    return user_role(user) == Role.TEACHER


def teacher_students(teacher: AbstractBaseUser) -> QuerySet:
    """Students with an active enrollment in ``teacher``'s groups (SPEC §4).

    Registered with ``apps.students.policy``, which applies it as ``pk__in``.
    """
    own_groups = visible_groups(Group.objects.all(), teacher)
    studying = Enrollment.objects.active().filter(group__in=own_groups).values("student")
    return Student.all_objects.filter(pk__in=studying)


# Group fields that are money; hidden (card and history) from who may not see prices.
PRICE_FIELDS = frozenset({"monthly_price"})
# Enrollment fields teachers may not see (SPEC §4).
CONTRACT_FIELDS = frozenset({"contract_number"})


def can_see_price(user: AbstractBaseUser) -> bool:
    """Money is for managers and administrators; teachers see no prices (SPEC §4)."""
    return can_handle_money(user)


def can_see_contracts(user: AbstractBaseUser) -> bool:
    """Contract numbers: administrators, managers and supporters, not teachers (SPEC §4)."""
    return can_act_as(user, Role.MANAGER, Role.SUPPORTER)


def history_withheld_fields(user: AbstractBaseUser) -> dict[type[Model], frozenset[str]]:
    """Fields of groups and enrollments whose changes ``user`` may not see."""
    withheld: dict[type[Model], frozenset[str]] = {}
    if not can_see_price(user):
        withheld[Group] = PRICE_FIELDS
    if not can_see_contracts(user):
        withheld[Enrollment] = CONTRACT_FIELDS
    return withheld


def refuse_archiving_enrolled_student(student: Student) -> None:
    """A student who still studies in a group is not archived (user's decision,
    2026-12-01): the seat and the monthly charges would go on. Registered with
    ``students.archiving.register_archive_guard``; the caller holds the
    student's lock, which enrolling takes too."""
    groups = [
        str(enrollment.group)
        for enrollment in Enrollment.objects.active()
        .filter(student_id=student.pk)
        .select_related("group")
        .order_by("pk")
    ]
    if groups:
        raise ValidationError(
            _("the student still studies in %(groups)s. Record leaving or a transfer first.")
            % {"groups": ", ".join(f"«{name}»" for name in groups)}
        )
