from dataclasses import dataclass
from datetime import date

from django.db.models import Sum
from django.db.models.functions import ExtractMonth

from apps.billing.models import Payment

from .models import Expense, ExpenseCategory


@dataclass(frozen=True)
class Totals:
    received: int
    spent: int

    @property
    def profit(self) -> int:
        return self.received - self.spent


@dataclass(frozen=True)
class MonthRow:
    month: date
    totals: Totals
    categories: dict[ExpenseCategory, int]


def _payments(start: date, end: date):
    return Payment.objects.filter(paid_on__gte=start, paid_on__lt=end)


def _expenses(start: date, end: date):
    return Expense.objects.filter(spent_on__gte=start, spent_on__lt=end)


def profit_report(year: int, branch_id: int | None = None) -> tuple[list[MonthRow], Totals]:
    start, end = date(year, 1, 1), date(year + 1, 1, 1)
    received = dict(
        _payments(start, end)
        .order_by()
        .annotate(month=ExtractMonth("paid_on"))
        .values("month")
        .annotate(total=Sum("amount"))
        .values_list("month", "total")
    )
    expenses = _expenses(start, end)
    if branch_id is not None:
        expenses = expenses.filter(branch_id=branch_id)
    spent: dict[int, dict[str, int]] = {}
    for month, category, total in (
        expenses.order_by()
        .annotate(month=ExtractMonth("spent_on"))
        .values("month", "category")
        .annotate(total=Sum("amount"))
        .values_list("month", "category", "total")
    ):
        spent.setdefault(month, {})[category] = total

    rows = []
    for month in range(1, 13):
        breakdown = spent.get(month, {})
        categories = {
            category: breakdown[category] for category in ExpenseCategory if category in breakdown
        }
        rows.append(
            MonthRow(
                date(year, month, 1),
                Totals(received.get(month, 0), sum(categories.values())),
                categories,
            )
        )
    return rows, Totals(sum(received.values()), sum(row.totals.spent for row in rows))


def month_bounds(day: date) -> tuple[date, date]:
    return day.replace(day=1), date(day.year + (day.month == 12), day.month % 12 + 1, 1)


def month_profit(day: date) -> int:
    start, end = month_bounds(day)
    received = _payments(start, end).aggregate(total=Sum("amount", default=0))["total"]
    spent = _expenses(start, end).aggregate(total=Sum("amount", default=0))["total"]
    return received - spent
