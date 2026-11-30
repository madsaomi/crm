"""The years the CRM works with, and month arithmetic inside them.

Outside 2000–2100 the sheet's «previous / next month» would step out of the
calendar (year 0 or 10000), and no real lesson is there anyway. Forms (the
sheet's month, opening a month, the reschedule date) and ``Lesson.clean``
all ask ``supported`` / ``validate_supported``, so the bound lives here only.
"""

from __future__ import annotations

import datetime

from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

FIRST_YEAR, LAST_YEAR = 2000, 2100
FIRST_MONTH = datetime.date(FIRST_YEAR, 1, 1)
LAST_MONTH = datetime.date(LAST_YEAR, 12, 1)


def supported(day: datetime.date) -> bool:
    return FIRST_YEAR <= day.year <= LAST_YEAR


def out_of_range_message() -> str:
    return _("Choose a date between %(first)s and %(last)s.") % {
        "first": FIRST_YEAR,
        "last": LAST_YEAR,
    }


def validate_supported(day: datetime.date | None) -> None:
    """Form-field validator: ``ValidationError`` for a date outside the CRM's years."""
    if day is not None and not supported(day):
        raise ValidationError(out_of_range_message(), code="out_of_range")


def shift_month(first: datetime.date, delta: int) -> datetime.date | None:
    """The first day of the month ``delta`` months away, or ``None`` outside the years."""
    total = first.year * 12 + (first.month - 1) + delta
    year, month = divmod(total, 12)
    if not FIRST_YEAR <= year <= LAST_YEAR:
        return None
    return datetime.date(year, month + 1, 1)
