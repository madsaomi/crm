"""«My groups» on a manager's home page (SPEC §5.4.1).

One row per running group (not archived, not finished) with: seats, debtors,
students with absences in a row, and whether this month is still unopened.
Every figure comes from a fixed number of queries whatever the number of
groups: annotations on the groups query, plus one grouped query for debtors
and one for the latest marks. Debtors are money: they are computed only for
who may see money (``billing.policy.can_see_money``).

This module is the top of the dependency chain (nobody imports ``dashboard``).
"""

from __future__ import annotations

import datetime
from collections import Counter
from dataclasses import dataclass

from django.contrib.auth.base_user import AbstractBaseUser
from django.db.models import Count, Exists, F, OuterRef, QuerySet
from django.db.models.expressions import Window
from django.db.models.functions import RowNumber

from apps.accounts.roles import Role, can_act_as, is_admin
from apps.attendance.models import (
    Attendance,
    AttendanceStatus,
    Lesson,
    LessonStatus,
    effective_date_expr,
    effective_time_expr,
)
from apps.billing.balances import with_balance
from apps.groups.models import Enrollment, Group, GroupStatus
from apps.groups.policy import visible_groups
from apps.groups.seats import is_full, seats_label, with_enrolled_count
from apps.students.models import Student

# ASSUMPTION(Q-16): «absences in a row» = the student's last two marked lessons
# in the group are both absent or excused.
ABSENCES_IN_A_ROW = 2
ABSENT_STATUSES = (AttendanceStatus.ABSENT, AttendanceStatus.EXCUSED)


def can_see_my_groups(user: AbstractBaseUser) -> bool:
    """The «My groups» table is for managers and administrators; teachers and
    supporters keep the plain home page."""
    return can_act_as(user, Role.MANAGER)


def shows_all_groups_by_default(user: AbstractBaseUser) -> bool:
    """Administrators see every group at once; managers choose «All groups»."""
    return is_admin(user)


def wants_all_groups(user: AbstractBaseUser, requested: bool) -> bool:
    """The one place deciding between «My groups» and every group: administrators
    always see all, a manager when they asked for it (``?all=1``)."""
    return shows_all_groups_by_default(user) or requested


def can_toggle_all_groups(user: AbstractBaseUser) -> bool:
    return can_see_my_groups(user) and not shows_all_groups_by_default(user)


@dataclass(frozen=True)
class GroupRow:
    group: Group
    seats: str
    is_full: bool
    debtors: int
    absences_in_a_row_count: int
    month_unopened: bool
    # Contracts without a signature: arrives with task 08 (contracts); no model yet.
    unsigned_contracts: int | None = None


def my_groups_rows(
    user: AbstractBaseUser, *, today: datetime.date, everyone: bool
) -> list[GroupRow]:
    """Rows for ``user``: their own groups, or every group when ``everyone``
    (decided by ``wants_all_groups``).

    Only managers and administrators get rows, and both handle money
    (``MONEY_ROLES``), so the debtors column needs no separate money check."""
    if not can_see_my_groups(user):
        return []
    month = today.replace(day=1)
    groups = list(_groups(user, month, everyone=everyone))
    ids = [group.pk for group in groups]
    debtors = _debtors_by_group(ids)
    absences = _absences_by_group(ids)
    return [
        GroupRow(
            group=group,
            seats=seats_label(group),
            is_full=is_full(group),
            debtors=debtors.get(group.pk, 0),
            absences_in_a_row_count=absences.get(group.pk, 0),
            month_unopened=_overlaps(group, month) and not group.has_month_lessons,
        )
        for group in groups
    ]


def _groups(user: AbstractBaseUser, month: datetime.date, *, everyone: bool) -> QuerySet:
    queryset = visible_groups(Group.objects.all(), user).exclude(status=GroupStatus.FINISHED)
    if not everyone:
        queryset = queryset.filter(responsible_manager=user)
    # A month with only cancelled lessons counts as opened: the manager did
    # open it (cancelling is a later decision about single lessons).
    opened = Lesson.objects.filter(group=OuterRef("pk"), billing_month=month)
    return (
        with_enrolled_count(queryset)
        .annotate(has_month_lessons=Exists(opened))
        .select_related("teacher", "level")
        .order_by("level__name", "weekdays", "start_time", "pk")
    )


def _overlaps(group: Group, month: datetime.date) -> bool:
    """Whether the course runs in ``month`` (a group that has not started or
    has ended cannot have lessons to open).

    Inclusive at both ends: a course ending on the 1st or starting on the last
    day still has a lesson day in the month. A group whose weekdays give no
    lesson in the month anyway (a course of a few days) is still flagged:
    ``open_month`` refuses an empty month and says why.
    """
    next_month = (month.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
    return group.start_date < next_month and (group.end_date is None or group.end_date >= month)


def _debtors_by_group(group_ids: list[int]) -> dict[int, int]:
    """Students with an active enrollment in the group whose whole balance is negative."""
    studying = Enrollment.objects.active().filter(group__in=group_ids)
    in_debt = with_balance(Student.all_objects.filter(pk__in=studying.values("student"))).filter(
        balance__lt=0
    )
    rows = (
        studying.filter(student__in=in_debt.values("pk"))
        .order_by()
        .values("group")
        .annotate(total=Count("student", distinct=True))
        .values_list("group", "total")
    )
    return dict(rows)


def _absences_by_group(group_ids: list[int]) -> dict[int, int]:
    """Per group: active enrollments whose last ``ABSENCES_IN_A_ROW`` marks are all absences.

    Marks are ranked per enrollment by the day and time the lesson took place
    (a rescheduled lesson: its new day); cancelled lessons carry no marks.
    """
    latest = (
        Attendance.objects.filter(
            enrollment__in=Enrollment.objects.active().filter(group__in=group_ids),
            lesson__archived_at__isnull=True,
        )
        .exclude(lesson__status=LessonStatus.CANCELLED)
        .annotate(
            recency=Window(
                RowNumber(),
                partition_by=F("enrollment_id"),
                order_by=[
                    effective_date_expr("lesson__").desc(),
                    effective_time_expr("lesson__").desc(),
                    F("lesson_id").desc(),
                ],
            )
        )
        .filter(recency__lte=ABSENCES_IN_A_ROW)
        .values_list("enrollment__group_id", "enrollment_id", "status")
    )
    absent_marks: Counter[tuple[int, int]] = Counter()
    for group_id, enrollment_id, status in latest:
        if status in ABSENT_STATUSES:
            absent_marks[(group_id, enrollment_id)] += 1
    per_group: Counter[int] = Counter()
    for (group_id, _enrollment_id), count in absent_marks.items():
        if count == ABSENCES_IN_A_ROW:
            per_group[group_id] += 1
    return dict(per_group)
