"""Who sees and changes money (SPEC §4, §5.4.1, §5.8).

Money is for administrators and managers only (``accounts.roles.MONEY_ROLES``,
the one definition ``groups.policy.can_see_price`` uses too): teachers and
supporters see no sums, no billing regions, no billing screens and no
changes of billing rows in any history. Restoring an archived charge or
payment is for administrators (SPEC §6.1).
"""

from __future__ import annotations

from django.contrib.auth.base_user import AbstractBaseUser
from django.db.models import Model

from apps.accounts.roles import MONEY_ROLES, Role, can_act_as, can_handle_money

from .models import Charge, Discount, Payment

__all__ = ["MONEY_ROLES", "RESTORE_ROLES", "can_change_money", "can_see_money"]

RESTORE_ROLES = (Role.ADMIN,)
BILLING_MODELS: tuple[type[Model], ...] = (Charge, Discount, Payment)


def _all_fields(model: type[Model]) -> frozenset[str]:
    """Every stored field of ``model``: all of a billing row is money."""
    return frozenset(field.name for field in model._meta.concrete_fields)


def can_see_money(user: AbstractBaseUser) -> bool:
    """Sums, balances, discounts and payments: administrators and managers (SPEC §4)."""
    return can_handle_money(user)


def can_change_money(user: AbstractBaseUser) -> bool:
    """Charging, recalculating, discounts and payments (SPEC §5.4.1): the same roles."""
    return can_handle_money(user)


def can_restore_money(user: AbstractBaseUser) -> bool:
    return can_act_as(user, *RESTORE_ROLES)


def history_withheld_fields(user: AbstractBaseUser) -> dict[type[Model], frozenset[str]]:
    """Billing fields whose changes ``user`` may not see in a card's history.

    The billing regions are not built for such a user at all, so their rows
    never reach a history; this is the second line, for any card that would.
    """
    if can_see_money(user):
        return {}
    return {model: _all_fields(model) for model in BILLING_MODELS}
