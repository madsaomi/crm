"""Money screens: a group's charges by month, charging, recalculation,
discounts, payments, cancelling and restoring, and the debtors list.

Every screen shares ``BillingSection``: only administrators and managers
open them (``accounts.roles.MONEY_ROLES``); a teacher or a supporter gets a
403 on every one, an anonymous visitor the sign-in page. Restoring a
cancelled charge or payment is for administrators (the shared
``RestoreView``). Changes go through ``services``.

Charging (the month or one enrollment) takes the month in the POST body,
through one form and one answer (``CONVENTIONS.md``, «HTMX: контракт»): a
malformed month is a 400 with ``HX-Reswap: none``; a refusal of the service
is a message on the page the action came from.

The screens live in ``screens/`` (charges, payments, discounts, debtors);
this module keeps their names importable as ``billing.views``.
"""

from .screens.base import BillingSection
from .screens.charges import (
    ArchiveChargeView,
    ChargeEnrollmentView,
    ChargeFormView,
    ChargeMonthView,
    ChargeRestoreView,
    GroupChargesView,
    RecalculateChargeView,
)
from .screens.debtors import DebtorListView
from .screens.discounts import DiscountView, RemoveDiscountView
from .screens.payments import (
    ArchivePaymentView,
    PaymentCreateView,
    PaymentListView,
    PaymentRestoreView,
)

__all__ = [
    "ArchiveChargeView",
    "ArchivePaymentView",
    "BillingSection",
    "ChargeEnrollmentView",
    "ChargeFormView",
    "ChargeMonthView",
    "ChargeRestoreView",
    "DebtorListView",
    "DiscountView",
    "GroupChargesView",
    "PaymentCreateView",
    "PaymentListView",
    "PaymentRestoreView",
    "RecalculateChargeView",
    "RemoveDiscountView",
]
