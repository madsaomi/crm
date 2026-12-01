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
from django.db.models import Case, Count, Exists, F, OuterRef, Q, QuerySet, When
from django.db.models.expressions import Window
from django.db.models.functions import RowNumber

from apps.accounts.roles import Role, can_act_as, is_admin
from apps.attendance.models import Attendance, AttendanceStatus, Lesson, LessonStatus
from apps.billing.balances import with_balance
from apps.billing.policy import can_see_money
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


def can_toggle_all_groups(user: AbstractBaseUser) -> bool:
    return can_see_my_groups(user) and not shows_all_groups_by_default(user)


@dataclass(frozen=True)
class GroupRow:
    group: Group
    seats: str
    is_full: bool
    debtors: int | None  # None: the reader may not see money
    absent_in_a_row: int
    month_unopened: bool
    # Contracts without a signature: arrives with task 08 (contracts); no model yet.
    unsigned_contracts: int | None = None


def my_groups_rows(
    user: AbstractBaseUser, *, today: datetime.date, everyone: bool
) -> list[GroupRow]:
    """Rows for ``user``: their own groups, or every group when ``everyone``
    (administrators always)."""
    if not can_see_my_groups(user):
        return []
    month = today.replace(day=1)
    groups = list(_groups(user, month, everyone=everyone or shows_all_groups_by_default(user)))
    ids = [group.pk for group in groups]
    debtors = _debtors_by_group(ids) if can_see_money(user) else None
    absences = _absences_by_group(ids)
    return [
        GroupRow(
            group=group,
            seats=seats_label(group),
            is_full=is_full(group),
            debtors=None if debtors is None else debtors.get(group.pk, 0),
            absent_in_a_row=absences.get(group.pk, 0),
            month_unopened=_overlaps(group, month) and not group.has_month_lessons,
        )
        for group in groups
    ]


def _groups(user: AbstractBaseUser, month: datetime.date, *, everyone: bool) -> QuerySet:
    queryset = visible_groups(Group.objects.all(), user).exclude(status=GroupStatus.FINISHED)
    if not everyone:
        queryset = queryset.filter(responsible_manager=user)
    opened = Lesson.objects.filter(group=OuterRef("pk"), billing_month=month)
    return (
        with_enrolled_count(queryset)
        .annotate(has_month_lessons=Exists(opened))
        .select_related("teacher", "level")
        .order_by("level__name", "weekdays", "start_time", "pk")
    )


def _overlaps(group: Group, month: datetime.date) -> bool:
    """Whether the course runs in ``month`` (a group that has not started or
    has ended cannot have lessons to open)."""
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
    lesson = "lesson__"
    on_day = Case(
        When(
            Q(**{lesson + "status": LessonStatus.RESCHEDULED})
            & Q(**{lesson + "rescheduled_to_date__isnull": False}),
            then=F(lesson + "rescheduled_to_date"),
        ),
        default=F(lesson + "date"),
    )
    at_time = Case(
        When(
            Q(**{lesson + "status": LessonStatus.RESCHEDULED})
            & Q(**{lesson + "rescheduled_to_time__isnull": False}),
            then=F(lesson + "rescheduled_to_time"),
        ),
        default=F(lesson + "start_time"),
    )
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
                order_by=[on_day.desc(), at_time.desc(), F("lesson_id").desc()],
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
