"""Home page stat of billing (``apps.ui.home``): the debts, for money roles."""

from __future__ import annotations

import datetime

from django.db.models import Count, Sum
from django.urls import reverse
from django.utils.translation import ngettext

from apps.core.money import format_sum
from apps.students.models import Student
from apps.ui.home import StatValue

from .balances import with_balance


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
