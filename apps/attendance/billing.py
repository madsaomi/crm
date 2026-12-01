"""Which lessons of a billing month are paid for (SPEC §5.8).

The one place that knows the rule «a month is 12 lessons». ``assign_billability``
is pure: it sees only the lessons it is given and touches no database, so the
services call it under the group lock with every lesson of the billing month
and save just the rows whose flag changed.
"""

from __future__ import annotations

import calendar
import datetime
from collections.abc import Iterable
from dataclasses import dataclass

from apps.groups.models import Group
from apps.groups.weekdays import from_mask

from .models import Lesson, LessonQuerySet, LessonStatus

ONE_DAY = datetime.timedelta(days=1)

# ASSUMPTION(Q-04): a month is billed as 12 lessons even when the calendar has
# 13 class days. Every class day gets a lesson (attendance is marked on all of
# them); only the first 12 by date are billable, the rest are «extra».
BILLABLE_LESSONS_PER_MONTH = 12


def assign_billability(lessons: Iterable[Lesson]) -> list[Lesson]:
    """Set ``is_billable`` on ``lessons`` (one group, one billing month).

    The first ``BILLABLE_LESSONS_PER_MONTH`` lessons that will take place,
    ranked by their actual date and time (a rescheduled lesson by the day it
    moved to), are billable; everything else is not.
    ASSUMPTION(Q-05): a cancelled lesson frees its place, so the next lesson
    of the month becomes billable. Archived lessons are never billable.

    Returns the lessons whose flag changed (new, unsaved lessons included when
    their flag differs from the default).
    """
    lessons = list(lessons)
    taking_place = sorted(
        (
            lesson
            for lesson in lessons
            if not lesson.is_archived and lesson.status != LessonStatus.CANCELLED
        ),
        key=lambda lesson: (lesson.effective_date, lesson.effective_time, lesson.pk or 0),
    )
    billable = {id(lesson) for lesson in taking_place[:BILLABLE_LESSONS_PER_MONTH]}
    changed = []
    for lesson in lessons:
        flag = id(lesson) in billable
        if lesson.is_billable != flag:
            lesson.is_billable = flag
            changed.append(lesson)
    return changed


def month_capacity(group: Group, year: int, month: int) -> int:
    """The schedule slots of ``group`` in ``(year, month)``, capped at 12.

    The number of days of the group's weekdays that fall in the month within
    the course dates, never more than ``BILLABLE_LESSONS_PER_MONTH``. Counted
    by the schedule, not by the ``Lesson`` rows: cancelling or moving a lesson
    does not shrink the month (SPEC §5.8). A month the course runs all through
    has capacity 12; the first or last month (the course starts or ends
    mid-month) has fewer (Q-13).
    """
    weekdays = set(from_mask(group.weekdays))
    _, last_day = calendar.monthrange(year, month)
    start = max(datetime.date(year, month, 1), group.start_date)
    end = datetime.date(year, month, last_day)
    if group.end_date is not None:
        end = min(end, group.end_date)
    slots = 0
    day = start
    while day <= end:
        if day.weekday() in weekdays:
            slots += 1
        day += ONE_DAY
    return min(BILLABLE_LESSONS_PER_MONTH, slots)


def billable_lessons(group_id: int, billing_month: datetime.date) -> LessonQuerySet:
    """The lessons of ``group_id`` paid for in ``billing_month``: the flags
    ``assign_billability`` keeps, with ``effective_on`` (the day the lesson
    takes place) annotated. The billing app reads them here and never ranks
    lessons itself; it reads them under the group lock, which every writer
    of the flags holds."""
    return (
        Lesson.objects.filter(group_id=group_id, billing_month=billing_month, is_billable=True)
        .with_effective_date()
        .order_by("effective_on", "pk")
    )


def has_lessons(group_id: int, billing_month: datetime.date) -> bool:
    """Whether ``billing_month`` is open for the group (any lesson, cancelled too)."""
    return Lesson.objects.filter(group_id=group_id, billing_month=billing_month).exists()


@dataclass(frozen=True)
class StartBilling:
    """How a student starting on a day meets the group's billing, up to a month.

    ``billing_month``: the first billing month (not later than the month
    asked about) with a billable lesson on or after the start, by the day it
    takes place; ``None`` when there is none yet. ``first_lesson_billable``:
    whether the student's very first lesson (the first lesson taking place on
    or after the start) is a billable one.
    ASSUMPTION(Q-15): a first lesson that is a month's unbilled «extra»
    lesson (Q-04) is free anyway, so it counts as the trial.
    """

    billing_month: datetime.date | None
    first_lesson_billable: bool


def start_billings(
    group_id: int, start_dates: Iterable[datetime.date], *, up_to: datetime.date
) -> dict[datetime.date, StartBilling]:
    """``StartBilling`` for each of ``start_dates`` in the group, in one query,
    looking at billing months up to ``up_to`` only (S7-OOD-11).

    A billing month is ranked by its lessons' flags (``assign_billability``),
    so a lesson moved into the next month still counts in its own month
    (Q-05).

    Limitation (S7-CA-17): the first lesson is looked for only among billing
    months not later than ``up_to``. While a later month is the first one (its
    lessons are not opened yet, or every earlier lesson was cancelled), the
    result says «no first lesson yet» for ``up_to`` rather than naming that
    later month; ``first_lesson_billable`` is then ``False``. Charging that
    later month asks again with its own ``up_to`` and gets it right.
    """
    starts = set(start_dates)
    if not starts:
        return {}
    rows = list(
        Lesson.objects.filter(group_id=group_id, billing_month__lte=up_to)
        .exclude(status=LessonStatus.CANCELLED)
        .with_effective_date()
        .with_effective_time()
        .filter(effective_on__gte=min(starts))
        .order_by("effective_on", "effective_at", "pk")
        .values_list("effective_on", "billing_month", "is_billable")
    )
    result = {}
    for start in starts:
        after = [row for row in rows if row[0] >= start]
        months = [month for _day, month, billable in after if billable]
        result[start] = StartBilling(
            billing_month=min(months) if months else None,
            first_lesson_billable=bool(after) and after[0][2],
        )
    return result


def start_billing_for(
    group_id: int, start_date: datetime.date, *, up_to: datetime.date
) -> StartBilling:
    """``start_billings`` for one start date."""
    return start_billings(group_id, [start_date], up_to=up_to)[start_date]
