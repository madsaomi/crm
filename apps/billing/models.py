"""Money: discounts and monthly charges of enrollments, payments of students (SPEC §5.8).

Every row is an ``AuditedModel``: its changes are in the history, and a
mistake is archived, never deleted. Rows are created and changed only by
``apps.billing.services``, which lock what the rules depend on.
"""

from __future__ import annotations

import datetime

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext, pgettext_lazy
from django.utils.translation import gettext_lazy as _

from apps.attendance.billing import BILLABLE_LESSONS_PER_MONTH
from apps.core.models import ArchivedWithReason, AuditedModel, unique_among_not_archived
from apps.core.money import format_sum
from apps.groups.models import Enrollment
from apps.students.models import Student

from .calculation import DiscountTerms


def _sum_or_empty(value: int | None) -> str:
    return format_sum(value) if value is not None else "—"


def _month_label(day: datetime.date) -> str:
    return f"{day:%m.%Y}"


class DiscountKind(models.TextChoices):
    """The discounts of the centre (SPEC §5.8); a manager chooses one by hand."""

    # xgettext:no-python-format
    FAMILY = "family", _("15% family / second course")
    # xgettext:no-python-format
    STAFF_RELATIVE = "staff_relative", _("20% staff relative")
    PERCENT = "percent", _("Other: percent")
    FIXED_PRICE = "fixed_price", _("Other: fixed price")


# The percent of the kinds that have one of their own.
KIND_PERCENT = {DiscountKind.FAMILY: 15, DiscountKind.STAFF_RELATIVE: 20}
# Kinds that need a reason (SPEC §5.8: «другие скидки … с причиной»).
KINDS_WITH_REASON = frozenset({DiscountKind.PERCENT, DiscountKind.FIXED_PRICE})


class Discount(AuditedModel):
    """The one discount of an enrollment (SPEC §5.8: discounts do not add up).

    A change of the discount is an edit of this row (its history shows it);
    removing it archives the row. Charges already made keep their amount:
    a new discount reaches them only by an explicit recalculation.
    """

    enrollment = models.ForeignKey(
        Enrollment, verbose_name=_("enrollment"), on_delete=models.PROTECT, related_name="discounts"
    )
    kind = models.CharField(_("discount"), max_length=20, choices=DiscountKind.choices)
    percent = models.PositiveSmallIntegerField(
        _("percent"),
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(100)],
    )
    fixed_price = models.PositiveIntegerField(
        _("price per month, UZS"), null=True, blank=True, validators=[MinValueValidator(0)]
    )
    reason = models.CharField(_("reason"), max_length=200, blank=True)

    history_formatters = {"fixed_price": _sum_or_empty}

    class Meta(AuditedModel.Meta):
        verbose_name = _("discount")
        verbose_name_plural = _("discounts")
        ordering = ["pk"]
        constraints = [
            unique_among_not_archived(
                "enrollment",
                name="discount_one_per_enrollment",
                message=_("The enrollment already has a discount."),
            ),
            models.CheckConstraint(
                condition=Q(percent__isnull=True) | Q(percent__gte=1, percent__lte=100),
                name="discount_percent_range",
            ),
        ]

    def __str__(self) -> str:
        label = self.get_kind_display()
        if self.kind == DiscountKind.FIXED_PRICE and self.fixed_price is not None:
            return f"{label}: {self.fixed_price_display}"
        if self.kind == DiscountKind.PERCENT and self.percent is not None:
            return f"{label}: {self.percent}%"
        return label

    @property
    def fixed_price_display(self) -> str:
        return format_sum(self.fixed_price) if self.fixed_price is not None else ""

    @property
    def terms(self) -> DiscountTerms:
        if self.kind == DiscountKind.FIXED_PRICE:
            return DiscountTerms(fixed_price=self.fixed_price)
        return DiscountTerms(percent=self.percent)

    def clean(self) -> None:
        super().clean()
        self.reason = (self.reason or "").strip()
        errors: dict[str, str] = {}
        # A value that does not fit the kind is refused, not silently replaced (S7-API-05).
        if self.kind != DiscountKind.FIXED_PRICE and self.fixed_price is not None:
            errors["fixed_price"] = gettext("A price is only for «Other: fixed price».")
        if self.kind in KIND_PERCENT:
            own = KIND_PERCENT[DiscountKind(self.kind)]
            if self.percent is not None and self.percent != own:
                errors["percent"] = gettext("This discount is always %(percent)s%%.") % {
                    "percent": own
                }
            self.percent = own
        elif self.kind == DiscountKind.PERCENT:
            if self.percent is None:
                errors["percent"] = gettext("Enter the percent of the discount.")
        elif self.kind == DiscountKind.FIXED_PRICE:
            if self.percent is not None:
                errors["percent"] = gettext("A percent is not for «Other: fixed price».")
            if self.fixed_price is None:
                errors["fixed_price"] = gettext("Enter the price per month with the discount.")
        if self.kind in KINDS_WITH_REASON and not self.reason:
            errors["reason"] = gettext("Say why the discount is given.")
        if errors:
            raise ValidationError(errors)


class Charge(ArchivedWithReason):
    """What an enrollment owes for one billing month (SPEC §5.8).

    Keeps how the sum was made: the group's price then, the number of
    lessons paid for, whether the first lesson was a free trial, the
    discount applied, and the calculated sum. ``amount`` is what is owed:
    the calculated sum, or a sum a manager set by recalculation, with the
    ``reason`` of the last recalculation (both shown in the history).
    """

    enrollment = models.ForeignKey(
        Enrollment, verbose_name=_("enrollment"), on_delete=models.PROTECT, related_name="charges"
    )
    billing_month = models.DateField(_("billing month"))
    base_price = models.PositiveIntegerField(_("price per month, UZS"))
    lessons = models.PositiveSmallIntegerField(
        _("lessons paid"), validators=[MaxValueValidator(BILLABLE_LESSONS_PER_MONTH)]
    )
    trial = models.BooleanField(_("trial lesson"), default=False)
    discount_kind = models.CharField(
        _("discount"), max_length=20, choices=DiscountKind.choices, blank=True
    )
    discount_percent = models.PositiveSmallIntegerField(_("discount, %"), null=True, blank=True)
    discount_fixed_price = models.PositiveIntegerField(
        _("discount price, UZS"), null=True, blank=True
    )
    calculated_amount = models.PositiveIntegerField(_("calculated sum, UZS"))
    amount = models.PositiveIntegerField(_("sum, UZS"))
    reason = models.CharField(_("reason for recalculation"), max_length=200, blank=True)

    history_formatters = {
        "billing_month": _month_label,
        "base_price": format_sum,
        "discount_fixed_price": _sum_or_empty,
        "calculated_amount": format_sum,
        "amount": format_sum,
    }

    class Meta(ArchivedWithReason.Meta):
        verbose_name = _("charge")
        verbose_name_plural = _("charges")
        ordering = ["billing_month", "pk"]
        constraints = [
            unique_among_not_archived(
                "enrollment",
                "billing_month",
                name="charge_one_per_enrollment_month",
                message=_("This month is already charged for the enrollment."),
            ),
            models.CheckConstraint(
                condition=Q(lessons__lte=BILLABLE_LESSONS_PER_MONTH), name="charge_lessons_range"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.billing_month:%m.%Y} · {format_sum(self.amount)}"

    def _archive_update_fields(self) -> list[str]:
        fields = super()._archive_update_fields()
        if not self.is_archived:
            # Restoration can correct an invalid trial in the same history row.
            fields.extend(
                (
                    "base_price",
                    "lessons",
                    "trial",
                    "discount_kind",
                    "discount_percent",
                    "discount_fixed_price",
                    "calculated_amount",
                    "amount",
                )
            )
        return fields

    @property
    def is_recalculated(self) -> bool:
        return self.amount != self.calculated_amount or bool(self.reason)

    @property
    def amount_display(self) -> str:
        return format_sum(self.amount)

    @property
    def discount_label(self) -> str:
        """``Other: percent: 10%``; empty without a discount."""
        if not self.discount_kind:
            return ""
        label = DiscountKind(self.discount_kind).label
        if self.discount_kind == DiscountKind.FIXED_PRICE:
            return f"{label}: {_sum_or_empty(self.discount_fixed_price)}"
        if self.discount_kind == DiscountKind.PERCENT:
            return f"{label}: {self.discount_percent}%"
        return str(label)


class PaymentMethod(models.TextChoices):
    CASH = "cash", pgettext_lazy("payment method", "Cash")
    CARD = "card", pgettext_lazy("payment method", "Card")
    BANK_TRANSFER = "bank_transfer", pgettext_lazy("payment method", "Bank transfer")
    QR = "qr", pgettext_lazy("payment method", "QR")
    CLICK = "click", "Click"
    PAYME = "payme", "Payme"


class Payment(ArchivedWithReason):
    """Money a student paid, entered by hand (no online integrations, SPEC §5.8)."""

    student = models.ForeignKey(
        Student, verbose_name=_("student"), on_delete=models.PROTECT, related_name="payments"
    )
    amount = models.PositiveIntegerField(_("sum, UZS"), validators=[MinValueValidator(1)])
    paid_on = models.DateField(_("date"))
    method = models.CharField(_("payment method"), max_length=20, choices=PaymentMethod.choices)
    received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("received by"),
        on_delete=models.PROTECT,
        related_name="+",
    )
    comment = models.CharField(_("comment"), max_length=200, blank=True)

    history_formatters = {"amount": format_sum}
    history_hidden_fields = ("student",)

    class Meta(ArchivedWithReason.Meta):
        verbose_name = _("payment")
        verbose_name_plural = _("payments")
        ordering = ["-paid_on", "-pk"]
        indexes = [
            # The payment list (month filter and date order), the profit report
            # and the home page's received stat all range over paid_on.
            models.Index(fields=["paid_on"], name="payment_paid_on_idx"),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="payment_amount_positive"),
        ]

    def __str__(self) -> str:
        return f"{self.paid_on:%d.%m.%Y} · {format_sum(self.amount)}"

    @property
    def amount_display(self) -> str:
        return format_sum(self.amount)
