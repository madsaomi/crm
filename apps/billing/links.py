"""Addresses of the billing screens, built in one place (``?month=YYYY-MM`` included)."""

from __future__ import annotations

import datetime

from django.urls import reverse


def _with_month(url: str, month: datetime.date | None) -> str:
    return f"{url}?month={month:%Y-%m}" if month is not None else url


def group_charges_url(group_pk: int, month: datetime.date | None = None) -> str:
    return _with_month(reverse("billing:group_charges", args=[group_pk]), month)


def charge_month_url(group_pk: int) -> str:
    return reverse("billing:group_charge_month", args=[group_pk])


def charge_enrollment_url(enrollment_pk: int, month: datetime.date) -> str:
    return _with_month(reverse("billing:enrollment_charge", args=[enrollment_pk]), month)


def recalculate_url(charge_pk: int) -> str:
    return reverse("billing:charge_recalculate", args=[charge_pk])


def discount_url(enrollment_pk: int) -> str:
    return reverse("billing:enrollment_discount", args=[enrollment_pk])


def remove_discount_url(enrollment_pk: int) -> str:
    return reverse("billing:enrollment_discount_remove", args=[enrollment_pk])


def payment_url(student_pk: int) -> str:
    return reverse("billing:student_payment", args=[student_pk])
