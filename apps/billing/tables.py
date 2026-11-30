"""What the billing regions and pages show: a group's charges for a month,
a student's money. Each is a fixed number of queries, whatever the rows."""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field
from typing import Any

from django.utils.translation import gettext_lazy as _

from apps.attendance.billing import billable_lessons
from apps.core.money import format_sum
from apps.groups.models import Enrollment, Group
from apps.students.models import Student
from apps.ui.listing import RowAction

from . import links
from .balances import Balance, student_balance
from .discounts import family_discount_notice
from .models import Charge, Discount, Payment
from .services import is_first_month, studies_in

RECALCULATE = RowAction(
    label=_("Recalculate"), url_for=lambda charge: links.recalculate_url(charge.pk)
)


@dataclass
class GroupChargesTable:
    month: datetime.date
    is_open: bool
    rows: list[dict[str, Any]] = field(default_factory=list)
    missing: int = 0
    total: int = 0

    @property
    def total_display(self) -> str:
        return format_sum(self.total)


def group_charges_table(group: Group, month: datetime.date) -> GroupChargesTable:
    """The enrollments of ``group`` studying in ``month`` and their charges.

    A row without a charge offers «Charge»; a transfer in its first month is
    flagged (ASSUMPTION(Q-09): it is charged only by an explicit action).
    """
    lessons = list(billable_lessons(group.pk, month))
    table = GroupChargesTable(month=month, is_open=bool(lessons))
    if not lessons:
        return table
    enrollments = [
        enrollment
        for enrollment in Enrollment.objects.filter(group=group)
        .select_related("student")
        .order_by("student__last_name", "student__first_name", "pk")
        if studies_in(enrollment, lessons)
    ]
    charges = {
        charge.enrollment_id: charge
        for charge in Charge.objects.filter(enrollment__in=enrollments, billing_month=month)
    }
    charge_one = RowAction(
        label=_("Charge"),
        url_for=lambda enrollment: links.charge_enrollment_url(enrollment.pk, month),
        method="post",
    )
    for enrollment in enrollments:
        charge = charges.get(enrollment.pk)
        if charge is None:
            table.missing += 1
            actions = [(charge_one, charge_one.url(enrollment))]
        else:
            table.total += charge.amount
            actions = [(RECALCULATE, RECALCULATE.url(charge))]
        table.rows.append(
            {
                "enrollment": enrollment,
                "student": enrollment.student,
                "charge": charge,
                "is_transfer": bool(enrollment.transferred_from_id)
                and is_first_month(enrollment, lessons),
                "actions": actions,
            }
        )
    return table


@dataclass
class StudentMoney:
    balance: Balance
    enrollments: list[dict[str, Any]]
    charges: list[Charge]
    payments: list[Payment]


def student_money(student: Student) -> StudentMoney:
    """The balance, the active enrollments with their discounts (and the 15%
    hint or warning), every charge and every payment of ``student``."""
    enrollments = list(
        Enrollment.objects.active()
        .filter(student=student)
        .select_related("student", "group__teacher", "group__level")
        .order_by("start_date", "pk")
    )
    discounts = {
        discount.enrollment_id: discount
        for discount in Discount.objects.filter(enrollment__in=enrollments)
    }
    rows = []
    for enrollment in enrollments:
        discount = discounts.get(enrollment.pk)
        rows.append(
            {
                "enrollment": enrollment,
                "discount": discount,
                "notice": family_discount_notice(enrollment, discount),
                "discount_url": links.discount_url(enrollment.pk),
                "remove_url": links.remove_discount_url(enrollment.pk) if discount else None,
            }
        )
    charges = list(
        Charge.objects.filter(enrollment__student=student)
        .select_related("enrollment__group__teacher", "enrollment__group__level")
        .order_by("-billing_month", "pk")
    )
    payments = list(
        Payment.objects.filter(student=student)
        .select_related("received_by")
        .order_by("-paid_on", "-pk")
    )
    return StudentMoney(
        balance=student_balance(student), enrollments=rows, charges=charges, payments=payments
    )
