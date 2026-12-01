"""A student's balance: payments − charges (SPEC §5.8); negative is a debt.

Payments and charges are summed in two separate subqueries keyed on the
student only, so joining other tables (the debtors list filters by branch
and group) never multiplies a sum, and the sum is always the student's whole
balance, whatever group the list was narrowed to. Archived rows do not count.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.db.models import F, IntegerField, OuterRef, QuerySet, Subquery, Sum, Value
from django.db.models.functions import Coalesce

from apps.core.money import format_sum
from apps.students.models import Student

from .models import Charge, Payment


@dataclass(frozen=True)
class Balance:
    paid: int
    charged: int

    @property
    def amount(self) -> int:
        return self.paid - self.charged

    @property
    def is_debt(self) -> bool:
        return self.amount < 0

    @property
    def amount_display(self) -> str:
        return format_sum(self.amount)

    @property
    def debt_display(self) -> str:
        return format_sum(-self.amount)

    @property
    def paid_display(self) -> str:
        return format_sum(self.paid)

    @property
    def charged_display(self) -> str:
        return format_sum(self.charged)


def _sum_subquery(queryset: QuerySet, student_path: str) -> Coalesce:
    total = (
        queryset.filter(**{student_path: OuterRef("pk")})
        .order_by()
        .values(student_path)
        .annotate(total=Sum("amount"))
        .values("total")
    )
    return Coalesce(Subquery(total, output_field=IntegerField()), Value(0))


def with_balance(students: QuerySet) -> QuerySet:
    """Annotate ``paid``, ``charged`` and ``balance`` (``paid − charged``) on students."""
    return students.annotate(
        paid=_sum_subquery(Payment.objects.all(), "student"),
        charged=_sum_subquery(Charge.objects.all(), "enrollment__student"),
    ).annotate(balance=F("paid") - F("charged"))


def student_balance(student: Student) -> Balance:
    row = with_balance(Student.all_objects.filter(pk=student.pk)).values("paid", "charged").get()
    return Balance(paid=row["paid"], charged=row["charged"])
