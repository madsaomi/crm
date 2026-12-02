"""Money columns of the group and student cards (apps.groups.roster):
this month's charge and the student's balance; only for who may see money."""

from __future__ import annotations

from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.money import format_sum
from apps.groups.roster import RosterColumn, RosterValue, register_roster_column
from apps.students.models import Student

from .balances import with_balance
from .models import Charge
from .policy import can_see_money


def month_sums(group, enrollments, user):
    """This month's charge of each enrollment (none yet: no value)."""
    if not can_see_money(user):
        return None
    month = timezone.localdate().replace(day=1)
    charges = Charge.objects.filter(enrollment__in=enrollments, billing_month=month)
    return {charge.enrollment_id: RosterValue(format_sum(charge.amount)) for charge in charges}


def balances(group, enrollments, user):
    """Each student's whole balance; a debt in red, as on the debtors list."""
    if not can_see_money(user):
        return None
    students = with_balance(
        Student.all_objects.filter(pk__in={e.student_id for e in enrollments})
    ).values_list("pk", "balance")
    by_student = dict(students)
    values = {}
    for enrollment in enrollments:
        amount = by_student.get(enrollment.student_id, 0)
        values[enrollment.pk] = RosterValue(format_sum(amount), alert=amount < 0)
    return values


def register() -> None:
    register_roster_column(
        RosterColumn(
            key="month_sum",
            label=_("This month"),
            values=month_sums,
            order=10,
            on_student_card=True,
        )
    )
    register_roster_column(
        RosterColumn(
            key="balance", label=_("Balance"), values=balances, order=20, on_student_card=True
        )
    )
