"""How a charge is made from a month's billable lessons (SPEC §5.8).

The lessons and their flags come from ``apps.attendance.billing`` (this app
never ranks lessons); the sums from ``calculation``. ``services`` calls these
under its locks, ``tables`` to show what a charge would be.

* An enrollment is charged for a billing month when its dates meet the
  month's billable lessons (``studies_in``).
* In any month, the billable lessons before the student's first lesson are
  not paid (``passed``): a lesson of an earlier billing month moved past the
  start can make that month the first one, and the next month still has
  lessons before the start (S7-OOD-10).
* The first billing month is the earliest one with a billable lesson on or
  after the start (``attendance.billing.first_billing_months``). There a new
  student whose first lesson is billable has the trial free
  (``trial_applies``) — once: not when another charge of the student already
  has it, whatever the order the months were charged in (S7-CA-09).
"""

from __future__ import annotations

import datetime
from collections.abc import Iterable, Sequence

from apps.attendance.billing import StartBilling, month_capacity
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
    next month stays in its own billing month (Q-05).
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


def starts_within(
    enrollment: Enrollment,
    billing_month: datetime.date,
    lessons: Sequence[Lesson],
    start: StartBilling,
) -> bool:
    """Whether the student joins during this month: its first billing month,
    or a month with lessons before the start (S7-OOD-10). A transfer is not
    charged automatically for such a month (ASSUMPTION(Q-09))."""
    return is_first_month(billing_month, start) or passed(enrollment, lessons) > 0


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


def other_trial_charge(student_id: int, *, exclude_pk: int | None) -> Charge | None:
    """A live charge of the student, other than ``exclude_pk``, that has the
    trial: not archived, on an enrollment that is not archived either
    (S7-OOD-19). The one check of «the trial is used» for charging,
    recalculating and restoring (S7-OOD-16); callers hold the student's lock."""
    charges = Charge.objects.filter(
        enrollment__student_id=student_id, enrollment__archived_at__isnull=True, trial=True
    )
    if exclude_pk is not None:
        charges = charges.exclude(pk=exclude_pk)
    return charges.order_by("billing_month", "pk").first()


def other_trial_exists(student_id: int, *, exclude_pk: int | None) -> bool:
    """Whether ``other_trial_charge`` finds one (``trial_applies`` asks this;
    ``restore_charge`` needs the charge itself, to name its month)."""
    return other_trial_charge(student_id, exclude_pk=exclude_pk) is not None


def trial_applies(charge: Charge, enrollment: Enrollment, start: StartBilling) -> bool:
    """Whether ``charge`` takes the trial lesson off.

    In the first billing month, for a student who may have a trial, whose
    first lesson is billable (ASSUMPTION(Q-15): a first lesson that is a
    month's unbilled «extra» lesson is free anyway — it was the trial), and
    only when no other live charge of the student has the trial already
    (S7-CA-09). A charge that has the trial keeps it on recalculation while
    the student may have one at all (S7-OOD-17), even if lessons moved since.
    The callers hold the student's lock.
    """
    if not has_trial(enrollment):
        return False
    if other_trial_exists(enrollment.student_id, exclude_pk=charge.pk):
        return False
    if charge.pk is not None and charge.trial:
        return True
    return is_first_month(charge.billing_month, start) and start.first_lesson_billable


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
    trial = trial_applies(charge, enrollment, start)
    capacity = month_capacity(group, charge.billing_month.year, charge.billing_month.month)
    charge.base_price = group.monthly_price
    charge.lessons = billable_count(
        passed=passed(enrollment, lessons), trial=trial, capacity=capacity
    )
    charge.trial = trial
    charge.discount_kind = discount.kind if discount else ""
    charge.discount_percent = discount.percent if discount else None
    charge.discount_fixed_price = discount.fixed_price if discount else None
    terms = discount.terms if discount else NO_DISCOUNT
    charge.calculated_amount = month_amount(group.monthly_price, charge.lessons, terms)
    charge.amount = charge.calculated_amount
