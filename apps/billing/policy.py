"""Who sees and changes money (SPEC §4, §5.4.1, §5.8).

Money is for administrators and managers only: teachers and supporters see
no sums, no billing regions, no billing screens and no changes of billing
rows in any history. ``MONEY_ROLES`` is every billing screen's read and
write roles; ``can_see_money`` is the one check the card regions ask.
"""

from __future__ import annotations

from django.contrib.auth.base_user import AbstractBaseUser
from django.db.models import Model

from apps.accounts.roles import Role, can_act_as

from .models import Charge, Discount, Payment

MONEY_ROLES = (Role.ADMIN, Role.MANAGER)

# Every field of the billing rows is about money.
CHARGE_FIELDS = frozenset(
    {
        "enrollment",
        "billing_month",
        "base_price",
        "lessons",
        "trial",
        "discount_kind",
        "discount_percent",
        "discount_fixed_price",
        "calculated_amount",
        "amount",
        "reason",
    }
)
DISCOUNT_FIELDS = frozenset({"enrollment", "kind", "percent", "fixed_price", "reason"})
PAYMENT_FIELDS = frozenset({"student", "amount", "paid_on", "method", "received_by", "comment"})


def can_see_money(user: AbstractBaseUser) -> bool:
    """Sums, balances, discounts and payments: administrators and managers (SPEC §4)."""
    return can_act_as(user, *MONEY_ROLES)


def can_change_money(user: AbstractBaseUser) -> bool:
    """Charging, recalculating, discounts and payments (SPEC §5.4.1): the same roles."""
    return can_act_as(user, *MONEY_ROLES)


def history_withheld_fields(user: AbstractBaseUser) -> dict[type[Model], frozenset[str]]:
    """Billing fields whose changes ``user`` may not see in a card's history.

    The billing regions are not built for such a user at all, so their rows
    never reach a history; this is the second line, for any card that would.
    """
    if can_see_money(user):
        return {}
    return {Charge: CHARGE_FIELDS, Discount: DISCOUNT_FIELDS, Payment: PAYMENT_FIELDS}
