"""Addresses of the catch-up screens, built in one place (``?student=``,
``?missed=`` and ``?next=`` included), so templates never put a catch-up URL
together."""

from __future__ import annotations

from collections.abc import Iterable
from urllib.parse import urlencode

from django.urls import reverse


def _query(url: str, **params) -> str:
    given = {name: value for name, value in params.items() if value}
    return f"{url}?{urlencode(given)}" if given else url


def list_url() -> str:
    return reverse("catchups:catchup_list")


def queue_url(**filters: str | None) -> str:
    return _query(reverse("catchups:queue"), **filters)


def assign_url() -> str:
    """POST the checked absences of the queue to open the form with them."""
    return reverse("catchups:assign")


def create_url(
    student_pk: int | None = None,
    *,
    missed: Iterable[int] = (),
    next_url: str | None = None,
) -> str:
    """The form of a new catch-up; ``student_pk`` and ``missed`` pre-fill it."""
    joined = ",".join(str(pk) for pk in missed) if missed else None
    return _query(
        reverse("catchups:catchup_create"),
        student=student_pk,
        missed=joined,
        next=next_url,
    )


def mark_done_url(catchup_pk: int) -> str:
    return reverse("catchups:catchup_done", args=[catchup_pk])


def update_url(catchup_pk: int, next_url: str | None = None) -> str:
    return _query(reverse("catchups:catchup_update", args=[catchup_pk]), next=next_url)


def mark_no_show_url(catchup_pk: int) -> str:
    return reverse("catchups:catchup_no_show", args=[catchup_pk])


def cancel_url(catchup_pk: int) -> str:
    return reverse("catchups:catchup_cancel", args=[catchup_pk])


def archive_url(catchup_pk: int) -> str:
    return reverse("catchups:catchup_archive", args=[catchup_pk])


def restore_url(catchup_pk: int) -> str:
    return reverse("catchups:catchup_restore", args=[catchup_pk])
