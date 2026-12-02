"""Billing timeline sources: payments, charges and discounts (money roles only)."""

from __future__ import annotations

import datetime

from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy

from apps.core.money import format_sum
from apps.students.timeline import (
    KIND_BILLING,
    TimelineEvent,
    TimelineSource,
    actor_name,
    event_datetime,
    register_timeline_source,
)

from .models import Charge, Discount, Payment
from .policy import MONEY_ROLES


def payment_events(
    student, user, before: datetime.datetime | None, limit: int
) -> list[TimelineEvent]:
    qs = Payment.objects.filter(student=student).select_related("received_by")
    if before is not None:
        qs = qs.filter(paid_on__lte=timezone.localdate(before))
        fetch_limit = limit + 10
    else:
        fetch_limit = limit
    qs = qs.order_by("-paid_on", "-created_at", "-pk")[:fetch_limit]

    events: list[TimelineEvent] = []
    for payment in qs:
        at = event_datetime(payment.paid_on, payment.created_at)
        if before is not None and at >= before:
            continue
        details = str(payment.get_method_display())
        if payment.comment:
            details = f"{details} · {payment.comment}"
        events.append(
            TimelineEvent(
                at=at,
                kind=KIND_BILLING,
                icon="cash",
                title=_("Payment %(amount)s") % {"amount": format_sum(payment.amount)},
                details=details,
                actor=actor_name(payment.received_by),
            )
        )
        if len(events) >= limit:
            break
    return events


def charge_events(
    student, user, before: datetime.datetime | None, limit: int
) -> list[TimelineEvent]:
    qs = Charge.objects.filter(enrollment__student=student).select_related(
        "enrollment__group__teacher", "enrollment__group__level"
    )
    if before is not None:
        qs = qs.filter(created_at__lt=before)
    qs = qs.order_by("-created_at", "-pk")[:limit]

    events: list[TimelineEvent] = []
    for charge in qs:
        parts = [str(charge.enrollment.group)]
        if charge.discount_label:
            parts.append(charge.discount_label)
        if charge.reason:
            parts.append(charge.reason)
        events.append(
            TimelineEvent(
                at=charge.created_at,
                kind=KIND_BILLING,
                icon="receipt",
                title=_("Charge %(amount)s for %(month)s")
                % {"amount": format_sum(charge.amount), "month": f"{charge.billing_month:%m.%Y}"},
                details=" · ".join(parts),
                url=charge.enrollment.get_absolute_url(),
            )
        )
    return events


def discount_events(
    student, user, before: datetime.datetime | None, limit: int
) -> list[TimelineEvent]:
    qs = Discount.objects.filter(enrollment__student=student).select_related(
        "enrollment__group__teacher", "enrollment__group__level"
    )
    if before is not None:
        qs = qs.filter(created_at__lt=before)
    qs = qs.order_by("-created_at", "-pk")[:limit]

    events: list[TimelineEvent] = []
    for discount in qs:
        parts = [str(discount.enrollment.group)]
        if discount.reason:
            parts.append(discount.reason)
        events.append(
            TimelineEvent(
                at=discount.created_at,
                kind=KIND_BILLING,
                icon="receipt",
                title=_("Discount: %(discount)s") % {"discount": str(discount)},
                details=" · ".join(parts),
                url=discount.enrollment.get_absolute_url(),
            )
        )
    return events


def register_billing_timeline() -> None:
    register_timeline_source(
        TimelineSource(
            key="billing_payments",
            label=_lazy("Payments"),
            roles=MONEY_ROLES,
            events=payment_events,
            kind=KIND_BILLING,
            order=10,
        )
    )
    register_timeline_source(
        TimelineSource(
            key="billing_charges",
            label=_lazy("Charges"),
            roles=MONEY_ROLES,
            events=charge_events,
            kind=KIND_BILLING,
            order=20,
        )
    )
    register_timeline_source(
        TimelineSource(
            key="billing_discounts",
            label=_lazy("Discounts"),
            roles=MONEY_ROLES,
            events=discount_events,
            kind=KIND_BILLING,
            order=25,
        )
    )
