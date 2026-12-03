"""Home page stats of billing (``apps.ui.home``), for money roles: the debts
and what came in this month."""

from __future__ import annotations

import datetime

from django.db.models import Count, Sum
from django.urls import reverse
from django.utils.http import urlencode
from django.utils.translation import ngettext

from apps.core.money import format_sum
from apps.core.months import shift_month
from apps.students.models import Student
from apps.ui.home import StatValue

from .balances import with_balance
from .models import Payment


def debts_stat(user, today: datetime.date) -> StatValue:
    """The whole debt of every student with a negative balance (archived too,
    as on the debtor list, ASSUMPTION(Q-14)), and how many students owe."""
    totals = (
        with_balance(Student.all_objects.all())
        .filter(balance__lt=0)
        .aggregate(total=Sum("balance"), students=Count("pk"))
    )
    students = totals["students"] or 0
    return StatValue(
        value=format_sum(-(totals["total"] or 0)),
        url=reverse("billing:debtor_list"),
        note=ngettext("%(count)d student owes", "%(count)d students owe", students)
        % {"count": students},
        alert=students > 0,
    )


def received_stat(user, today: datetime.date) -> StatValue:
    """Payments of this month (cancelled ones left out); opens the payments
    list filtered to the month, whose total row shows the same sum."""
    first = today.replace(day=1)
    payments = Payment.objects.filter(paid_on__gte=first)
    if after := shift_month(first, 1):
        payments = payments.filter(paid_on__lt=after)
    totals = payments.aggregate(total=Sum("amount", default=0), count=Count("pk"))
    query = urlencode({"month": f"{first:%Y-%m}"})
    return StatValue(
        value=format_sum(totals["total"]),
        url=f"{reverse('billing:payment_list')}?{query}",
        note=ngettext("%(count)d payment", "%(count)d payments", totals["count"])
        % {"count": totals["count"]},
    )
