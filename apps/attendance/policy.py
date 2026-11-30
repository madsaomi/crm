"""Access rules for lessons and attendance (SPEC §4, §5.4.1, §5.6)."""

from __future__ import annotations

from django.contrib.auth.base_user import AbstractBaseUser

from apps.accounts.roles import Role, can_act_as
from apps.groups.models import Group
from apps.groups.policy import visible_groups


def can_view_attendance(user: AbstractBaseUser, group: Group | None = None) -> bool:
    """Admins, managers and supporters read all groups; teachers only their own."""
    if can_act_as(user, Role.MANAGER, Role.SUPPORTER):
        return True
    if can_act_as(user, Role.TEACHER):
        if group is None:
            return True
        return visible_groups(Group.all_objects.filter(pk=group.pk), user).exists()
    return False


def can_mark_attendance(user: AbstractBaseUser, group: Group) -> bool:
    """Admins, managers, and the group's own teacher may mark attendance."""
    if can_act_as(user, Role.MANAGER):
        return True
    if can_act_as(user, Role.TEACHER):
        return visible_groups(Group.all_objects.filter(pk=group.pk), user).exists()
    return False


def can_manage_lessons(user: AbstractBaseUser) -> bool:
    """Opening a month and cancelling/rescheduling lessons are manager/admin actions."""
    return can_act_as(user, Role.MANAGER)
