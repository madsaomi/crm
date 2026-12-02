from datetime import date

from django.urls import reverse

from apps.core.money import format_sum
from apps.ui.home import StatValue

from .reporting import month_profit


def profit_stat(user, today: date) -> StatValue:
    profit = month_profit(today)
    return StatValue(
        value=format_sum(profit),
        url=reverse("expenses:profit_report"),
        alert=profit < 0,
    )
