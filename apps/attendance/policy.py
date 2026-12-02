"""Who sees and changes lessons and attendance (SPEC §4, §5.4.1, §5.6).

Which groups a user reaches is ``groups.policy.visible_groups`` (the
attendance screens use it as their ``scope_queryset``); these helpers answer
what the user may do there. An archived group's sheet opens read-only.
"""

from __future__ import annotations

from django.contrib.auth.base_user import AbstractBaseUser
from django.db.models import Model

from apps.accounts.roles import Role, can_act_as
from apps.groups.models import Group
from apps.groups.policy import can_see_price, visible_groups

from .models import Lesson

# Who opens attendance sheets at all (teachers: only their groups' sheets).
ATTENDANCE_READ_ROLES = (Role.ADMIN, Role.MANAGER, Role.SUPPORTER, Role.TEACHER)
ATTENDANCE_REPORT_ROLES = (Role.ADMIN, Role.MANAGER)

# Who opens months and cancels / moves / replans lessons (the screens' write roles).
LESSON_MANAGER_ROLES = (Role.ADMIN, Role.MANAGER)

# Lesson fields about money: hidden from the history of who may not see prices.
BILLING_FIELDS = frozenset({"is_billable", "billing_month"})


def can_view_any_attendance(user: AbstractBaseUser) -> bool:
    """Whether ``user``'s role reads attendance at all (teachers: their groups)."""
    return can_act_as(user, *ATTENDANCE_READ_ROLES)


def can_view_group_attendance(user: AbstractBaseUser, group: Group) -> bool:
    """Admins, managers and supporters read every group; teachers their own."""
    return visible_groups(Group.all_objects.filter(pk=group.pk), user).exists()


def can_mark_attendance(user: AbstractBaseUser, group: Group) -> bool:
    """Admins, managers and the group's own teacher mark; supporters only read."""
    if group.is_archived:
        return False
    if can_act_as(user, Role.MANAGER):
        return True
    return can_act_as(user, Role.TEACHER) and can_view_group_attendance(user, group)


def can_manage_lessons(user: AbstractBaseUser, group: Group) -> bool:
    """Opening a month, cancelling and moving lessons: admins and managers."""
    return not group.is_archived and can_act_as(user, *LESSON_MANAGER_ROLES)


def can_see_billing(user: AbstractBaseUser) -> bool:
    """Which lessons are paid for is money: admins and managers (SPEC §4)."""
    return can_see_price(user)


def lesson_withheld_fields(user: AbstractBaseUser) -> dict[type[Model], frozenset[str]]:
    """Lesson fields whose changes ``user`` may not see in the history."""
    return {} if can_see_billing(user) else {Lesson: BILLING_FIELDS}
