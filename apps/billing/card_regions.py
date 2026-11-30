"""Card regions registered on Group and Student by ``BillingConfig.ready``.

Both are built only for who may see money (``policy.can_see_money``): for a
teacher or a supporter ``build`` returns ``None``, so no sum, no billing
link and no billing row reaches the card or its history.
"""

from __future__ import annotations

from django.contrib.auth.base_user import AbstractBaseUser
from django.utils import timezone

from apps.groups.models import Group
from apps.students.models import Student
from apps.ui.card_regions import RegionContent

from . import links
from .models import Charge, Discount, Payment
from .policy import can_change_money, can_see_money, history_withheld_fields
from .tables import group_charges_table, student_money


def group_billing_region(group: Group, user: AbstractBaseUser) -> RegionContent | None:
    """This month's charges of the group; their changes join the card's history."""
    if not can_see_money(user):
        return None
    month = timezone.localdate().replace(day=1)
    table = group_charges_table(group, month)
    can_charge = can_change_money(user) and not group.is_archived
    return RegionContent(
        context={
            "table": table,
            "can_charge": can_charge,
            "charge_month_url": links.charge_month_url(group.pk),
            "charges_url": links.group_charges_url(group.pk, month),
            "next": group.get_absolute_url(),
        },
        history_records=list(
            Charge.all_objects.filter(enrollment__group=group, billing_month=month)
        ),
        withheld_fields=history_withheld_fields(user),
    )


def student_billing_region(student: Student, user: AbstractBaseUser) -> RegionContent | None:
    """Balance, discounts, charges and payments; all their changes (archived
    rows too) join the card's history."""
    if not can_see_money(user):
        return None
    return RegionContent(
        context={
            "money": student_money(student),
            "can_change": can_change_money(user) and not student.is_archived,
            "payment_url": links.payment_url(student.pk),
            "next": student.get_absolute_url(),
        },
        history_records=[
            *Charge.all_objects.filter(enrollment__student=student),
            *Discount.all_objects.filter(enrollment__student=student),
            *Payment.all_objects.filter(student=student),
        ],
        withheld_fields=history_withheld_fields(user),
    )
