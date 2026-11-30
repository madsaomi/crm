"""Changes to money that must not race (SPEC §5.8, §5.4.1).

Every function runs in one transaction and first locks the rows its rules
depend on, in the project's one lock order (``plans/CONVENTIONS.md``,
«Сервисы и блокировки»); each takes the ones it needs and skips the rest::

    enrollment → student → group → lesson → attendance → discount → charge
    → payment → booking → room → teacher

A set of rows of one type is locked in ``pk`` order, the whole set before
the next type (never enrollment by enrollment).

* ``charge_month``: the group's enrollments, their students, the group (not
  archived), then the month's discounts and charges. Creates the charges
  that do not exist yet; existing ones (and their manual sums) are kept, so
  it can be run again.
* ``charge_enrollment``: the enrollment, its student, the group, its
  discount, its charge of the month. The explicit action for an enrollment
  ``charge_month`` skips (a transfer in the month, ASSUMPTION(Q-09)).
* ``recalculate_charge``: the enrollment, its student, the group, its
  discount, the charge. Either by the rule again (the current price, lessons
  and discount) or to a sum the manager gives; a reason is required.
* ``set_discount`` / ``remove_discount``: the enrollment, its discount.
* ``register_payment``: the student.

The billable lessons are read, not locked, after the group lock: every
writer of their flags (``apps.attendance.services``) holds that lock, so the
set is stable while the charge is computed. The student lock serialises
charges of one student across groups, so the trial lesson is granted once.

Refusals are ``ValidationError`` keyed by the model field they are about
(``billing_month``, ``group``, ``enrollment``, ``amount``, ``reason``, and
``Discount`` / ``Payment`` fields), which the forms use for their fields too.
History rows are attributed to ``by``.
"""

from __future__ import annotations

import datetime
from collections.abc import Iterable, Sequence
from typing import NamedTuple

from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext as _

from apps.attendance.billing import billable_lessons
from apps.attendance.models import Lesson
from apps.groups.models import Enrollment, Group
from apps.students.models import Student

from .calculation import NO_DISCOUNT, billable_count, month_amount
from .models import Charge, Discount, DiscountKind, Payment, PaymentMethod

Actor = AbstractBaseUser | None


class ChargeRun(NamedTuple):
    """What ``charge_month`` did: the new charges, how many enrollments were
    charged already, and the enrollments left for the manager (Q-09)."""

    created: list[Charge]
    existing: int
    transfers: list[Enrollment]


# --- charging ---------------------------------------------------------------


def charge_month(group: Group, *, billing_month: datetime.date, by: Actor) -> ChargeRun:
    """Charge every enrollment of ``group`` that studies in ``billing_month``.

    Locks: the group's enrollments, their students, the group, the month's
    discounts and charges (see the module docstring).
    """
    with transaction.atomic():
        pks = list(
            Enrollment.objects.filter(group_id=group.pk).order_by("pk").values_list("pk", flat=True)
        )
        enrollments = list(Enrollment.objects.select_for_update().filter(pk__in=pks).order_by("pk"))
        students = _lock_students({e.student_id for e in enrollments})
        locked_group = _lock_open_group(group.pk)
        lessons = _month_lessons(locked_group, billing_month)
        charged = [e for e in enrollments if studies_in(e, lessons)]
        discounts = _lock_discounts(charged)
        existing = {
            charge.enrollment_id
            for charge in Charge.objects.select_for_update()
            .filter(enrollment__in=charged, billing_month=billing_month)
            .order_by("pk")
        }
        created, transfers = [], []
        for enrollment in charged:
            if enrollment.pk in existing:
                continue
            # ASSUMPTION(Q-09): a transfer is not charged for its first month
            # automatically; the manager charges it explicitly if needed.
            if enrollment.transferred_from_id and is_first_month(enrollment, lessons):
                transfers.append(enrollment)
                continue
            enrollment.student = students[enrollment.student_id]
            charge = Charge(enrollment=enrollment, billing_month=billing_month)
            _fill(charge, enrollment, locked_group, lessons, discounts.get(enrollment.pk))
            charge.full_clean()
            charge.save_as(by)
            created.append(charge)
    return ChargeRun(created, len(existing), transfers)


def charge_enrollment(enrollment: Enrollment, *, billing_month: datetime.date, by: Actor) -> Charge:
    """Charge one enrollment for ``billing_month`` (also a transfer in its first month).

    Locks: the enrollment, its student, the group, its discount, its charge.
    """
    with transaction.atomic():
        locked = _lock_enrollment(enrollment.pk)
        locked.student = _lock_students({locked.student_id})[locked.student_id]
        group = _lock_open_group(locked.group_id)
        lessons = _month_lessons(group, billing_month)
        if not studies_in(locked, lessons):
            raise ValidationError(
                {"billing_month": _("The student does not study in the group this month.")}
            )
        discount = _lock_discounts([locked]).get(locked.pk)
        if _lock_charge(locked, billing_month) is not None:
            raise ValidationError(
                {"billing_month": _("This month is already charged for the enrollment.")}
            )
        charge = Charge(enrollment=locked, billing_month=billing_month)
        _fill(charge, locked, group, lessons, discount)
        charge.full_clean()
        charge.save_as(by)
    return charge


def recalculate_charge(charge: Charge, *, amount: int | None, reason: str, by: Actor) -> Charge:
    """Recalculate ``charge``: by the rule again (``amount=None``: the group's
    current price, lessons and discount) or to the given ``amount``.

    The reason is required and kept on the charge; the history shows the
    old and new sums. Locks: enrollment, student, group, discount, charge.
    """
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"reason": _("Say why the charge is recalculated.")})
    if amount is not None and amount < 0:
        raise ValidationError({"amount": _("The sum cannot be negative.")})
    with transaction.atomic():
        stored = Charge.objects.filter(pk=charge.pk).values("enrollment_id").first()
        if stored is None:
            raise ValidationError({"amount": _("The charge is in the archive.")})
        enrollment = _lock_enrollment(stored["enrollment_id"])
        enrollment.student = _lock_students({enrollment.student_id})[enrollment.student_id]
        group = _lock_open_group(enrollment.group_id)
        discount = _lock_discounts([enrollment]).get(enrollment.pk)
        locked = Charge.objects.select_for_update().get(pk=charge.pk)
        if amount is None:
            lessons = _month_lessons(group, locked.billing_month)
            _fill(locked, enrollment, group, lessons, discount)
        else:
            locked.amount = amount
        locked.reason = reason
        locked.full_clean()
        locked.save_as(by, reason=reason)
    return locked


# --- discounts --------------------------------------------------------------


def set_discount(
    enrollment: Enrollment,
    *,
    kind: DiscountKind,
    percent: int | None = None,
    fixed_price: int | None = None,
    reason: str = "",
    by: Actor,
) -> Discount:
    """Give ``enrollment`` this discount, replacing the one it has (one per
    enrollment, SPEC §5.8). Charges made already keep their sums.

    Locks: the enrollment, its discount.
    """
    with transaction.atomic():
        locked = _lock_enrollment(enrollment.pk)
        discount = _lock_discounts([locked]).get(locked.pk) or Discount(enrollment=locked)
        discount.kind = kind
        discount.percent = percent
        discount.fixed_price = fixed_price
        discount.reason = reason
        discount.full_clean()
        discount.save_as(by)
    return discount


def remove_discount(enrollment: Enrollment, *, by: Actor) -> bool:
    """Remove (archive) the discount of ``enrollment``; ``True`` if there was one.

    Locks: the enrollment, its discount.
    """
    with transaction.atomic():
        locked = _lock_enrollment(enrollment.pk)
        discount = _lock_discounts([locked]).get(locked.pk)
        return discount.archive(by=by) if discount is not None else False


# --- payments ---------------------------------------------------------------


def register_payment(
    student: Student,
    *,
    amount: int,
    paid_on: datetime.date,
    method: PaymentMethod,
    comment: str = "",
    by: AbstractBaseUser,
) -> Payment:
    """Record money ``student`` paid, received by ``by``. Locks: the student."""
    with transaction.atomic():
        locked = _lock_students({student.pk})[student.pk]
        if locked.is_archived:
            raise ValidationError({"student": _("The student is in the archive.")})
        payment = Payment(
            student=locked,
            amount=amount,
            paid_on=paid_on,
            method=method,
            comment=(comment or "").strip(),
            received_by=by,
        )
        payment.full_clean()
        payment.save_as(by)
    return payment


# --- the rule ---------------------------------------------------------------


def _month_lessons(group: Group, billing_month: datetime.date) -> list[Lesson]:
    """The billable lessons of the month (``apps.attendance.billing``), or a
    refusal when the month is not open in attendance yet."""
    lessons = list(billable_lessons(group.pk, billing_month))
    if not lessons:
        raise ValidationError(
            {
                "billing_month": _(
                    "Open %(month)s in the attendance sheet first: the charge is made "
                    "from the month's lessons."
                )
                % {"month": f"{billing_month:%m.%Y}"}
            }
        )
    return lessons


def studies_in(enrollment: Enrollment, lessons: Sequence[Lesson]) -> bool:
    """Whether the enrollment's dates meet the month's billable lessons."""
    first, last = lessons[0].effective_on, lessons[-1].effective_on
    if enrollment.start_date > last:
        return False
    return enrollment.end_date is None or enrollment.end_date >= first


def is_first_month(enrollment: Enrollment, lessons: Sequence[Lesson]) -> bool:
    """Whether the billing month of ``lessons`` is the student's first: the
    first lesson falls in that calendar month or later (with ``studies_in``:
    before the month's last billable lesson). A cancelled first lesson of the
    month or a start on a day without a lesson does not move it."""
    return enrollment.start_date >= lessons[0].billing_month


def _passed(enrollment: Enrollment, lessons: Iterable[Lesson]) -> int:
    """Billable lessons of the month before the student's first lesson; the
    lesson on that day counts as remaining.

    ASSUMPTION(Q-05): cancelled lessons are not billable, so not counted; a
    rescheduled lesson counts by the day it moved to, in its own billing month
    (both by ``apps.attendance.billing``).
    """
    return sum(1 for lesson in lessons if lesson.effective_on < enrollment.start_date)


def has_trial(enrollment: Enrollment) -> bool:
    """Whether the first lesson of ``enrollment`` is a free trial (SPEC §5.8).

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


def _fill(
    charge: Charge,
    enrollment: Enrollment,
    group: Group,
    lessons: Sequence[Lesson],
    discount: Discount | None,
) -> None:
    """Compute ``charge`` by the rule: price, lessons, trial, discount, sums."""
    first_month = is_first_month(enrollment, lessons)
    trial = first_month and has_trial(enrollment)
    passed = _passed(enrollment, lessons) if first_month else 0
    charge.base_price = group.monthly_price
    charge.lessons = billable_count(passed=passed, trial=trial)
    charge.trial = trial
    charge.discount_kind = discount.kind if discount else ""
    charge.discount_percent = discount.percent if discount else None
    charge.discount_fixed_price = discount.fixed_price if discount else None
    terms = discount.terms if discount else NO_DISCOUNT
    charge.calculated_amount = month_amount(group.monthly_price, charge.lessons, terms)
    charge.amount = charge.calculated_amount


# --- locks ------------------------------------------------------------------


def _lock_enrollment(pk: int) -> Enrollment:
    enrollment = Enrollment.all_objects.select_for_update().get(pk=pk)
    if enrollment.is_archived:
        raise ValidationError({"enrollment": _("The enrollment is in the archive.")})
    return enrollment


def _lock_students(pks: Iterable[int]) -> dict[int, Student]:
    rows = Student.all_objects.select_for_update().filter(pk__in=list(pks)).order_by("pk")
    return {student.pk: student for student in rows}


def _lock_open_group(pk: int) -> Group:
    group = Group.all_objects.select_for_update().get(pk=pk)
    if group.is_archived:
        raise ValidationError({"group": _("The group is in the archive.")})
    return group


def _lock_discounts(enrollments: Iterable[Enrollment]) -> dict[int, Discount]:
    rows = Discount.objects.select_for_update().filter(enrollment__in=list(enrollments))
    return {discount.enrollment_id: discount for discount in rows.order_by("pk")}


def _lock_charge(enrollment: Enrollment, billing_month: datetime.date) -> Charge | None:
    return (
        Charge.objects.select_for_update()
        .filter(enrollment=enrollment, billing_month=billing_month)
        .first()
    )
