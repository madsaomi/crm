"""Card regions registered on Group and Student by ``BillingConfig.ready``.

Both are built only for who may see money (``policy.can_see_money``): for a
teacher or a supporter ``build`` returns ``None``, so no sum, no billing
link and no billing row reaches the card or its history.
"""

from __future__ import annotations

from django.contrib.auth.base_user import AbstractBaseUser
from django.utils import timezone

from apps.attendance.realtime import attendance_topic
from apps.groups.models import Enrollment, Group
from apps.students.models import Student
from apps.ui.card_regions import RegionContent

from . import links
from .models import Charge, Discount, Payment
from .policy import (
    can_change_money,
    can_restore_money,
    can_see_money,
    history_withheld_fields,
)
from .realtime import money_topic
from .tables import group_charges_table, student_money


def group_billing_region(group: Group, user: AbstractBaseUser) -> RegionContent | None:
    """This month's charges of the group; their changes join the card's history."""
    if not can_see_money(user):
        return None
    month = timezone.localdate().replace(day=1)
    card_url = group.get_absolute_url()
    can_change = can_change_money(user)
    table = group_charges_table(group, month, can_change=can_change)
    return RegionContent(
        context={
            "table": table,
            "topic": money_topic(group),
            "attendance_topic": attendance_topic(group),
            "can_charge": can_change and not group.is_archived,
            "has_actions": can_change,
            "charge_month_url": links.charge_month_url(group.pk),
            "charges_url": links.group_charges_url(group.pk, month),
            "next": card_url,
        },
        history_records=list(
            Charge.all_objects.filter(enrollment__group=group, billing_month=month)
        ),
        withheld_fields=history_withheld_fields(user),
    )


def enrollment_billing_region(
    enrollment: Enrollment, user: AbstractBaseUser
) -> RegionContent | None:
    return student_billing_region(enrollment.student, user, enrollment=enrollment)


def student_billing_region(
    student: Student, user: AbstractBaseUser, *, enrollment: Enrollment | None = None
) -> RegionContent | None:
    """Balance, discounts, charges and payments; all their changes (archived
    rows too) join the card's history."""
    if not can_see_money(user):
        return None
    card_url = (enrollment or student).get_absolute_url()
    charges = Charge.all_objects.filter(enrollment__student=student)
    discounts = Discount.all_objects.filter(enrollment__student=student)
    if enrollment is not None:
        charges = charges.filter(enrollment=enrollment)
        discounts = discounts.filter(enrollment=enrollment)
    can_change = can_change_money(user)
    return RegionContent(
        context={
            "money": student_money(
                student,
                can_change=can_change,
                can_restore=can_restore_money(user),
                enrollment=enrollment,
            ),
            "topic": money_topic(student),
            "for_enrollment": enrollment is not None,
            # ASSUMPTION(Q-14): an archived student with a debt can still pay.
            "can_change": can_change,
            "payment_url": links.payment_url(student.pk, next_url=card_url),
            "next": card_url,
        },
        history_records=[
            *charges,
            *discounts,
            *Payment.all_objects.filter(student=student),
        ],
        withheld_fields=history_withheld_fields(user),
    )
