"""Phone numbers: stored as digits only, shown grouped.

Uzbek numbers are stored as their 9 national digits (``934856080``), whether
typed as ``93 485 60 80``, ``+998 93 485-60-80`` or ``998934856080``; numbers
of other lengths (foreign, landline) keep all their digits. Storage and
search share these helpers, so a number matches however it was typed.
"""

from __future__ import annotations

import re

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

UZ_COUNTRY_CODE = "998"
UZ_NATIONAL_LENGTH = 9
MIN_DIGITS = 7
MAX_DIGITS = 15  # E.164

_NON_DIGITS = re.compile(r"[^0-9]")


def phone_digits(raw: str) -> str:
    """Only the ASCII digits of ``raw``."""
    return _NON_DIGITS.sub("", raw or "")


def _strip_country_code(digits: str) -> str:
    if digits.startswith(UZ_COUNTRY_CODE) and len(digits) > UZ_NATIONAL_LENGTH:
        return digits[len(UZ_COUNTRY_CODE) :]
    return digits


def normalize_phone(raw: str) -> str:
    """The canonical stored form of a typed phone number (see module docstring)."""
    digits = phone_digits(raw)
    if len(digits) == len(UZ_COUNTRY_CODE) + UZ_NATIONAL_LENGTH:
        return _strip_country_code(digits)
    return digits


def phone_search_variants(term: str) -> tuple[str, ...]:
    """Digit strings a (possibly partial) number typed into search may stand for.

    ``+998 93 485`` is ambiguous: the start of an international number
    (``93485``) or of a national one beginning ``99 8…``; both are searched.
    Longer than a national number, a leading 998 is always the country code.
    """
    digits = phone_digits(term)
    if not digits.startswith(UZ_COUNTRY_CODE):
        return (digits,)
    national = digits[len(UZ_COUNTRY_CODE) :]
    if len(digits) > UZ_NATIONAL_LENGTH:
        return (national,)
    return (digits, national)


def is_uzbek(digits: str) -> bool:
    return len(digits) == UZ_NATIONAL_LENGTH


def format_phone(digits: str) -> str:
    """``934856080`` → ``93 485 60 80``; other lengths are shown as stored."""
    if is_uzbek(digits):
        return f"{digits[:2]} {digits[2:5]} {digits[5:7]} {digits[7:]}"
    return digits


def phone_uri(digits: str) -> str:
    """A ``tel:`` link; Uzbek numbers get +998, longer ones are taken as international."""
    if is_uzbek(digits):
        return f"tel:+{UZ_COUNTRY_CODE}{digits}"
    if len(digits) > UZ_NATIONAL_LENGTH:
        return f"tel:+{digits}"
    return f"tel:{digits}"


def validate_phone(value: str) -> None:
    digits = normalize_phone(value)
    if not MIN_DIGITS <= len(digits) <= MAX_DIGITS:
        raise ValidationError(
            _("Enter a phone number, e.g. 93 485 60 80 or +998 93 485 60 80."),
            code="invalid_phone",
        )
