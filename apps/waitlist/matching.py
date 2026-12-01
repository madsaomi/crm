"""Which groups fit an application (SPEC §5.3, §5.4).

The candidates are found with one query: groups of the same direction, not
archived, not finished, whose course has not ended yet (an end date today or
later, or none; a group that starts later still counts), with a free seat
(``apps.groups.seats``), and — when the application names a level — of that
level. Strict preferences (branch, days, time) narrow the query; desirable
ones never remove a group, they only add a note. The notes are computed in
Python from rows loaded with ``select_related``, so the number of queries does
not grow with the number of groups.

A group fits the days when every day it meets is one the student named: a
student available on Mon/Wed/Fri can join a Mon/Wed/Fri group but not a
Tue/Thu/Sat one. The time matches when the group's start time is inside
``time_from``–``time_to`` (either end may be open).

Order: groups with no notes first, then those with notes; within each group
by start time. So the manager sees the best fits at the top.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.db.models import Q, QuerySet
from django.utils import timezone
from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _

from apps.groups.models import Group, GroupStatus
from apps.groups.seats import with_free_seats

from .models import Application

DAYS_MISMATCH = _("Days do not match")
BRANCH_MISMATCH = _("Another branch")
TIME_MISMATCH = _("Time is out of range")


@dataclass(frozen=True)
class GroupMatch:
    """One candidate group and why it does not fit completely (``notes``)."""

    group: Group
    notes: tuple[str | Promise, ...] = ()

    @property
    def is_full_match(self) -> bool:
        return not self.notes


def candidate_groups(application: Application) -> QuerySet[Group]:
    """The groups worth looking at, in one query (see the module docstring)."""
    today = timezone.localdate()
    groups = with_free_seats(
        Group.objects.filter(direction_id=application.direction_id)
        .exclude(status=GroupStatus.FINISHED)
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=today))
        .select_related("level", "teacher", "room__branch")
    )
    if application.level_id:
        groups = groups.filter(level_id=application.level_id)
    if application.branch_id and application.branch_strict:
        groups = groups.filter(room__branch_id=application.branch_id)
    if application.time_from and application.time_strict:
        groups = groups.filter(start_time__gte=application.time_from)
    if application.time_to and application.time_strict:
        groups = groups.filter(start_time__lte=application.time_to)
    return groups.order_by("start_time", "pk")


def days_fit(application: Application, group: Group) -> bool:
    """Every day the group meets is a day the student named (or they named none)."""
    if not application.days:
        return True
    return group.weekdays & ~application.days == 0


def time_fits(application: Application, group: Group) -> bool:
    """The group's start time is inside the preferred range (or none is set)."""
    if application.time_from and group.start_time < application.time_from:
        return False
    return not (application.time_to and group.start_time > application.time_to)


def group_notes(application: Application, group: Group) -> tuple[str | Promise, ...]:
    """What a desirable preference would prefer differently about ``group``."""
    notes: list[str | Promise] = []
    if application.branch_id and group.room.branch_id != application.branch_id:
        notes.append(BRANCH_MISMATCH)
    if not days_fit(application, group):
        notes.append(DAYS_MISMATCH)
    if not time_fits(application, group):
        notes.append(TIME_MISMATCH)
    return tuple(notes)


def _fits_strictly(application: Application, group: Group) -> bool:
    """A strict preference is a filter: any mismatch drops the group."""
    if application.branch_id and application.branch_strict:
        if group.room.branch_id != application.branch_id:
            return False
    if application.days and application.days_strict and not days_fit(application, group):
        return False
    return not (application.time_strict and not time_fits(application, group))


def matching_groups(application: Application) -> list[GroupMatch]:
    """The groups that fit ``application``, best first (see the module docstring)."""
    matches = [
        GroupMatch(group=group, notes=group_notes(application, group))
        for group in candidate_groups(application)
        if _fits_strictly(application, group)
    ]
    matches.sort(key=lambda match: (len(match.notes), match.group.start_time, match.group.pk))
    return matches
