"""Shared base of the group screens: the section and the list-filter helpers."""

from __future__ import annotations

import datetime
from collections.abc import Iterable

from django.db.models import QuerySet
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import User
from apps.accounts.roles import Role, user_role
from apps.ui.views import ScreenMixin, SectionAccessMixin

from ..models import Group
from ..policy import visible_groups

GROUP_RELATIONS = (
    "direction",
    "level",
    "textbook",
    "teacher",
    "room__branch",
    "responsible_manager",
)


class GroupSection(SectionAccessMixin, ScreenMixin):
    """Shared by every group screen; ``archivable_urls`` checks the views agree."""

    model = Group
    section_key = "groups"
    url_prefix = "groups:group"
    read_roles = (Role.ADMIN, Role.MANAGER, Role.SUPPORTER, Role.TEACHER)
    write_roles = (Role.ADMIN, Role.MANAGER)

    @classmethod
    def scope_queryset(cls, queryset: QuerySet, user) -> QuerySet:
        return visible_groups(queryset, user)


# --- list filters --------------------------------------------------------


def _teacher_choices(user) -> Iterable[tuple[int, str]]:
    """Teachers of the groups ``user`` may see (a teacher: only themselves)."""
    groups = visible_groups(Group.objects.all(), user)
    teachers = User.objects.filter(pk__in=groups.values("teacher")).order_by(
        "first_name", "last_name", "username"
    )
    return [(teacher.pk, str(teacher)) for teacher in teachers]


def _my_groups_choices(user) -> Iterable[tuple[int, str]]:
    """Only a manager has groups of their own to pick."""
    if user_role(user) != Role.MANAGER:
        return []
    return [(user.pk, _("Only mine"))]


def _parse_time(word: str) -> datetime.time | None:
    """``"9:00"`` / ``"09:00"`` → a time; anything else → ``None``."""
    try:
        return datetime.datetime.strptime(word, "%H:%M").time()
    except ValueError:
        return None


def _slot(group: Group) -> str:
    return f"{group.days_label} {group.start_time:%H:%M}–{group.end_time:%H:%M}"
