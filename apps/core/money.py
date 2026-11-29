"""Amounts of money: whole Uzbek sums (UZS), stored as integers (690 000, not 690)."""

from __future__ import annotations

from django.utils.translation import gettext as _


def format_sum(amount: int) -> str:
    """``690000`` → ``"690 000 сум"`` (thousands separated by spaces)."""
    grouped = f"{amount:,}".replace(",", " ")
    return _("%(amount)s UZS") % {"amount": grouped}


def parse_sum(text: str) -> str:
    """What a person typed (``"690 000"``, ``"690 000"``) without the separators."""
    return "".join(text.split())  # str.split() also splits on non-breaking spaces
