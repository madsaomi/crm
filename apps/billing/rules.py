"""How a charge is made from a month's billable lessons (SPEC §5.8).

The lessons and their flags come from ``apps.attendance.billing`` (this app
never ranks lessons); the sums from ``calculation``. ``services`` calls these
under its locks, ``tables`` to show what a charge would be.

* An enrollment is charged for a billing month when its dates meet the
  month's billable lessons (``studies_in``).
* Its first billing month is the earliest one with a billable lesson on or
  after its start (``attendance.billing.start_billing``); there the lessons
  before the start are not paid (``passed``) and, for a new student whose
  first lesson is a billable one, the trial is free (``trial_applies``).
"""

from __future__ import annotations

import datetime
from collections.abc import Iterable, Sequence

from apps.attendance.billing import StartBilling
from apps.attendance.models import Lesson
from apps.groups.models import Enrollment, Group

from .calculation import NO_DISCOUNT, billable_count, month_amount
from .models import Charge, Discount


def studies_in(enrollment: Enrollment, lessons: Sequence[Lesson]) -> bool:
    """Whether the enrollment's dates meet the month's billable lessons
    (``lessons``: one billing month, in the order they take place)."""
    first, last = lessons[0].effective_on, lessons[-1].effective_on
    if enrollment.start_date > last:
        return False
    return enrollment.end_date is None or enrollment.end_date >= first


def is_first_month(billing_month: datetime.date, start: StartBilling) -> bool:
    """Whether ``billing_month`` is the enrollment's first billing month (S7-CA-02).

    By the lessons' billing months, not the calendar: a lesson moved into the
    next month stays in its own billing month (Q-05), so no student gets a
    first month twice.
    """
    return start.billing_month == billing_month


def passed(enrollment: Enrollment, lessons: Iterable[Lesson]) -> int:
    """Billable lessons of the month before the student's first lesson; the
    lesson on that day counts as remaining.

    ASSUMPTION(Q-05): cancelled lessons are not billable, so not counted; a
    rescheduled lesson counts by the day it moved to, in its own billing month
    (both by ``apps.attendance.billing``).
    """
    return sum(1 for lesson in lessons if lesson.effective_on < enrollment.start_date)


def has_trial(enrollment: Enrollment) -> bool:
    """Whether the student may have a free trial with ``enrollment`` (SPEC §5.8).

    Only for a student who never studied at the centre: not marked
    «studied before», and this is their first enrollment by first lesson,
    then record number (of two started the same day exactly one is first).
    A transfer continues an earlier enrollment, so it has no trial (Q-09).
    ASSUMPTION(Q-06): the history in the CRM decides; archived enrollments
    are mistakes and do not count. With an incomplete history the manager
    corrects the sum by recalculation.
    """
    if enrollment.student.studied_before or enrollment.transferred_from_id:
        return False
    earlier = (
        Enrollment.objects.filter(student_id=enrollment.student_id)
        .exclude(pk=enrollment.pk)
        .order_by("start_date", "pk")
        .values_list("start_date", "pk")
        .first()
    )
    return earlier is None or earlier > (enrollment.start_date, enrollment.pk)


def trial_applies(
    enrollment: Enrollment, billing_month: datetime.date, start: StartBilling
) -> bool:
    """The trial lesson is taken off the first billing month — when the
    student's first lesson is a billable one. A first lesson that is the
    month's «extra» lesson (Q-04) is free anyway: it was the trial."""
    return (
        is_first_month(billing_month, start)
        and start.first_lesson_billable
        and has_trial(enrollment)
    )


def fill_charge(
    charge: Charge,
    *,
    enrollment: Enrollment,
    group: Group,
    lessons: Sequence[Lesson],
    discount: Discount | None,
    start: StartBilling,
) -> None:
    """Compute ``charge`` (its ``billing_month`` set) by the rule: price,
    lessons paid, trial, the discount's snapshot, and the sums."""
    first = is_first_month(charge.billing_month, start)
    trial = first and trial_applies(enrollment, charge.billing_month, start)
    charge.base_price = group.monthly_price
    charge.lessons = billable_count(passed=passed(enrollment, lessons) if first else 0, trial=trial)
    charge.trial = trial
    charge.discount_kind = discount.kind if discount else ""
    charge.discount_percent = discount.percent if discount else None
    charge.discount_fixed_price = discount.fixed_price if discount else None
    terms = discount.terms if discount else NO_DISCOUNT
    charge.calculated_amount = month_amount(group.monthly_price, charge.lessons, terms)
    charge.amount = charge.calculated_amount
