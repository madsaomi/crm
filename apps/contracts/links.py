"""Addresses of the contract screens, built in one place (``?number=`` and
``?next=`` included), so templates never put a contract URL together."""

from __future__ import annotations

from django.urls import reverse

from apps.ui.routing import query_url


def create_url(student_pk: int, number: str, *, next_url: str | None = None) -> str:
    """The form of a new contract, with its number and the card to come back to."""
    return query_url(
        reverse("contracts:student_contract_create", args=[student_pk]),
        number=number,
        next=next_url,
    )


def update_url(contract_pk: int) -> str:
    return reverse("contracts:contract_update", args=[contract_pk])


def archive_url(contract_pk: int) -> str:
    return reverse("contracts:contract_archive", args=[contract_pk])


def restore_url(contract_pk: int) -> str:
    return reverse("contracts:contract_restore", args=[contract_pk])


def scan_url(contract_pk: int) -> str:
    """The protected view of the scan (never ``MEDIA_URL``)."""
    return reverse("contracts:contract_scan", args=[contract_pk])
