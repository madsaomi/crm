"""Addresses of the waitlist screens, built in one place, so templates never
put a URL together (``?student=``, ``?application=`` and ``?next=`` included)."""

from __future__ import annotations

from django.urls import reverse

from apps.ui.routing import query_url

from .models import Application


def create_url(student_pk: int | None = None, *, next_url: str | None = None) -> str:
    """The form of a new application, optionally for a known student."""
    return query_url(reverse("waitlist:application_create"), student=student_pk, next=next_url)


def update_url(application_pk: int) -> str:
    return reverse("waitlist:application_update", args=[application_pk])


def archive_url(application_pk: int) -> str:
    return reverse("waitlist:application_archive", args=[application_pk])


def restore_url(application_pk: int) -> str:
    return reverse("waitlist:application_restore", args=[application_pk])


def enroll_url(application: Application, group_pk: int) -> str:
    """The usual enrollment screen, with the student put in and the card to
    come back to; ``application`` tells the hook whose status to update."""
    return query_url(
        reverse("groups:group_enroll", args=[group_pk]),
        student=application.student_id,
        application=application.pk,
        next=application.get_absolute_url(),
    )
