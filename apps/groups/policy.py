"""Who sees which groups and students, and what of them (SPEC §4, §7).

``visible_groups`` is the one place that scopes groups to a user. The group
screens use it as their ``scope_queryset``; ``teacher_students`` (a
teacher's students, registered with the students app) and later steps
(attendance) narrow their rows through it too, so the rule cannot drift.
``history_withheld_fields`` is the one place naming what a reader may not
see in the history of groups and enrollments (prices, contract numbers).
"""

from __future__ import annotations

from django.contrib.auth.base_user import AbstractBaseUser
from django.db.models import Model, QuerySet

from apps.accounts.roles import Role, can_act_as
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
    return can_act_as(user, Role.MANAGER)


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
