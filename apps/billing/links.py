"""Addresses of the billing screens, built in one place (``?month=`` and
``?next=`` included), so templates never put a billing URL together (S7-API-08)."""

from __future__ import annotations

import datetime
from urllib.parse import urlencode

from django.urls import reverse


def _query(url: str, **params: str | None) -> str:
    given = {name: value for name, value in params.items() if value}
    return f"{url}?{urlencode(given)}" if given else url


def _month(month: datetime.date | None) -> str | None:
    return f"{month:%Y-%m}" if month is not None else None


def group_charges_url(group_pk: int, month: datetime.date | None = None) -> str:
    return _query(reverse("billing:group_charges", args=[group_pk]), month=_month(month))


def charge_month_url(group_pk: int) -> str:
    """POST ``billing_month``: charge the group's month."""
    return reverse("billing:group_charge_month", args=[group_pk])


def charge_enrollment_url(enrollment_pk: int) -> str:
    """POST ``billing_month``: charge one enrollment (the same form as the month)."""
    return reverse("billing:enrollment_charge", args=[enrollment_pk])


def recalculate_url(charge_pk: int) -> str:
    return reverse("billing:charge_recalculate", args=[charge_pk])


def archive_charge_url(charge_pk: int) -> str:
    return reverse("billing:charge_archive", args=[charge_pk])


def restore_charge_url(charge_pk: int) -> str:
    return reverse("billing:charge_restore", args=[charge_pk])


def discount_url(enrollment_pk: int, *, next_url: str | None = None) -> str:
    return _query(reverse("billing:enrollment_discount", args=[enrollment_pk]), next=next_url)


def remove_discount_url(enrollment_pk: int) -> str:
    return reverse("billing:enrollment_discount_remove", args=[enrollment_pk])


def payment_url(student_pk: int, *, next_url: str | None = None) -> str:
    return _query(reverse("billing:student_payment", args=[student_pk]), next=next_url)


def archive_payment_url(payment_pk: int) -> str:
    return reverse("billing:payment_archive", args=[payment_pk])


def restore_payment_url(payment_pk: int) -> str:
    return reverse("billing:payment_restore", args=[payment_pk])
