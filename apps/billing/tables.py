"""What the billing regions and pages show: a group's charges for a month,
a student's money. Each is a fixed number of queries, whatever the rows.

Row actions are ``apps.ui.listing.RowAction`` pairs for
``components/row_actions.html``, with their URLs from ``links``; only the
actions the reader may take are listed.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field
from typing import Any

from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

from apps.attendance.billing import billable_lessons, has_lessons, start_billings
from apps.core.money import format_sum
from apps.groups.models import Enrollment, Group
from apps.students.models import Student
from apps.ui.listing import RowAction

from . import links
from .balances import Balance, student_balance
from .discounts import family_discount_notices
from .models import Charge, Discount, Payment
from .rules import starts_within, studies_in

Action = tuple[RowAction, str]


# ``components/row_actions.html`` adds ``?next=`` to links and posts ``next``.
RECALCULATE = RowAction(
    label=_("Recalculate"), url_for=lambda c: links.recalculate_url(c.pk), modal=True
)


def _recalculate(charge: Charge) -> Action:
    return RECALCULATE, RECALCULATE.url(charge)


def _charge_actions(charge: Charge) -> list[Action]:
    """A live charge: recalculate it, or cancel it (a mistake)."""
    return [_recalculate(charge), _cancel(links.archive_charge_url(charge.pk))]


def _discount_actions(enrollment: Enrollment, has_discount: bool) -> list[Action]:
    """Give or change the discount; remove it (POST, confirmed). The URLs carry
    no ``next``: ``row_actions.html`` adds it once."""
    edit = RowAction(
        label=_("Change discount") if has_discount else _("Give discount"),
        url_for=lambda e: links.discount_url(e.pk),
        modal=True,
    )
    actions = [(edit, edit.url(enrollment))]
    if has_discount:
        remove = RowAction(
            label=_("Remove"),
            url_for=lambda e: links.remove_discount_url(e.pk),
            method="post",
            style="btn btn-danger",
            confirm=_("Remove the discount?"),
        )
        actions.append((remove, remove.url(enrollment)))
    return actions


def _cancel(url: str) -> Action:
    label = pgettext_lazy("money row action", "Cancel")
    action = RowAction(label=label, url_for=lambda _row: url, style="btn btn-danger", modal=True)
    return action, url


def _restore(url: str) -> Action:
    action = RowAction(
        label=_("Restore"),
        url_for=lambda _row: url,
        method="post",
        confirm=_("Restore this record? It counts in the balance again."),
    )
    return action, url


@dataclass
class GroupChargesTable:
    month: datetime.date
    is_open: bool
    all_cancelled: bool = False
    rows: list[dict[str, Any]] = field(default_factory=list)
    # Not charged yet: «Charge the month» would charge these…
    missing: int = 0
    # …but not these: transfers joining this month, charged one by one (Q-09, S7-API-12).
    transfers_missing: int = 0
    total: int = 0

    @property
    def total_display(self) -> str:
        return format_sum(self.total)


def group_charges_table(
    group: Group, month: datetime.date, *, can_change: bool
) -> GroupChargesTable:
    """The enrollments of ``group`` studying in ``month`` and their charges.

    A row without a charge offers «Charge» (an open group only); a charge
    offers «Recalculate» (by hand also in an archived group) and «Cancel». A
    transfer joining this month is flagged and counted apart from ``missing``
    (ASSUMPTION(Q-09): charged only explicitly; S7-API-12).
    """
    lessons = list(billable_lessons(group.pk, month))
    if not lessons:
        return GroupChargesTable(
            month=month, is_open=False, all_cancelled=has_lessons(group.pk, month)
        )
    table = GroupChargesTable(month=month, is_open=True)
    enrollments = [
        enrollment
        for enrollment in Enrollment.objects.filter(group=group)
        .select_related("student")
        .order_by("student__last_name", "student__first_name", "pk")
        if studies_in(enrollment, lessons)
    ]
    starts = start_billings(group.pk, {e.start_date for e in enrollments}, up_to=month)
    charges = {
        charge.enrollment_id: charge
        for charge in Charge.objects.filter(enrollment__in=enrollments, billing_month=month)
    }
    can_charge = can_change and not group.is_archived
    for enrollment in enrollments:
        charge = charges.get(enrollment.pk)
        is_transfer = bool(enrollment.transferred_from_id) and starts_within(
            enrollment, month, lessons, starts[enrollment.start_date]
        )
        if charge is not None:
            table.total += charge.amount
        elif is_transfer:
            table.transfers_missing += 1
        else:
            table.missing += 1
        table.rows.append(
            {
                "enrollment": enrollment,
                "student": enrollment.student,
                "charge": charge,
                "is_transfer": is_transfer,
                "charge_url": (
                    links.charge_enrollment_url(enrollment.pk)
                    if can_charge and charge is None
                    else None
                ),
                "actions": _charge_actions(charge) if can_change and charge else [],
            }
        )
    return table


@dataclass
class StudentMoney:
    balance: Balance
    enrollments: list[dict[str, Any]]
    charges: list[dict[str, Any]]
    payments: list[dict[str, Any]]
    has_actions: bool


def student_money(
    student: Student, *, can_change: bool, can_restore: bool, enrollment: Enrollment | None = None
) -> StudentMoney:
    """The balance, the active enrollments with their discounts (and the 15%
    hint or warning), every charge and payment of ``student`` — cancelled
    (archived) ones too, muted, with their reason."""
    active_enrollments = Enrollment.objects.active().filter(student=student)
    charges = Charge.all_objects.filter(enrollment__student=student)
    if enrollment is not None:
        active_enrollments = active_enrollments.filter(pk=enrollment.pk)
        charges = charges.filter(enrollment=enrollment)
    enrollments = list(
        active_enrollments.select_related("student", "group__teacher", "group__level").order_by(
            "start_date", "pk"
        )
    )
    discounts = {
        discount.enrollment_id: discount
        for discount in Discount.objects.filter(enrollment__in=enrollments)
    }
    notices = family_discount_notices(enrollments, discounts)
    enrollment_rows = [
        {
            "enrollment": enrollment,
            "discount": discounts.get(enrollment.pk),
            "notice": notices[enrollment.pk],
            "actions": _discount_actions(enrollment, enrollment.pk in discounts)
            if can_change
            else [],
        }
        for enrollment in enrollments
    ]
    charge_rows = []
    for charge in charges.select_related(
        "enrollment__group__teacher", "enrollment__group__level"
    ).order_by("-billing_month", "pk"):
        actions: list[Action] = []
        if charge.is_archived:
            if can_restore:
                actions.append(_restore(links.restore_charge_url(charge.pk)))
        elif can_change:
            actions.extend(_charge_actions(charge))
        charge_rows.append({"charge": charge, "actions": actions})
    payment_rows = []
    for payment in (
        Payment.all_objects.filter(student=student)
        .select_related("received_by")
        .order_by("-paid_on", "-pk")
    ):
        actions = []
        if payment.is_archived:
            if can_restore:
                actions.append(_restore(links.restore_payment_url(payment.pk)))
        elif can_change:
            actions.append(_cancel(links.archive_payment_url(payment.pk)))
        payment_rows.append({"payment": payment, "actions": actions})
    return StudentMoney(
        balance=student_balance(student),
        enrollments=enrollment_rows,
        charges=charge_rows,
        payments=payment_rows,
        has_actions=can_change or can_restore,
    )
