"""Addresses of the attendance screens, built in one place.

Views, card regions and redirects import these, so the sheet's query string
(``?month=YYYY-MM``) is written once.
"""

from __future__ import annotations

import datetime

from django.urls import reverse

from .models import Lesson


def sheet_url(group_pk: int, month: datetime.date | None = None) -> str:
    """The sheet of a group; for the month of ``month`` when given, else the current one."""
    url = reverse("attendance:group_attendance", args=[group_pk])
    return f"{url}?month={month:%Y-%m}" if month is not None else url


def lesson_sheet_url(lesson: Lesson) -> str:
    """The sheet showing ``lesson``: the month it takes place in."""
    return sheet_url(lesson.group_id, lesson.effective_date)


def mark_url(group_pk: int) -> str:
    return reverse("attendance:group_attendance_mark", args=[group_pk])


def open_month_url(group_pk: int) -> str:
    return reverse("attendance:group_attendance_open_month", args=[group_pk])
