"""Forms of the billing screens. Field names are the model fields they fill,
so a service's ``ValidationError`` lands next to the right input."""

from __future__ import annotations

from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.ui.forms import MonthField, StyledFormMixin, SumField

from .models import DiscountKind, PaymentMethod


class BillingMonthForm(forms.Form):
    """The month of a charge (``YYYY-MM``), posted or in ``?month=``."""

    billing_month = MonthField(label=_("Month"))


class GroupChargesMonthForm(forms.Form):
    """The month shown on a group's charges page (``?month=YYYY-MM``)."""

    month = MonthField(label=_("Month"))


class ArchiveForm(StyledFormMixin, forms.Form):
    """Cancelling a charge or a payment made by mistake: the reason is required."""

    archive_reason = forms.CharField(label=_("Reason"), max_length=200)


class DiscountForm(StyledFormMixin, forms.Form):
    kind = forms.ChoiceField(label=_("Discount"), choices=DiscountKind.choices)
    percent = forms.IntegerField(
        label=_("Percent"),
        required=False,
        min_value=1,
        max_value=100,
        help_text=_("For «Other: percent»."),
    )
    fixed_price = SumField(
        label=_("Price per month, UZS"),
        required=False,
        help_text=_("For «Other: fixed price»: what the month costs with the discount."),
    )
    reason = forms.CharField(
        label=_("Reason"),
        required=False,
        max_length=200,
        help_text=_("Required for other discounts."),
    )


class RecalculateMode:
    RULE = "rule"
    MANUAL = "manual"


class RecalculateForm(StyledFormMixin, forms.Form):
    mode = forms.ChoiceField(
        label=_("How"),
        choices=[
            (RecalculateMode.RULE, _("By the rule: current price, lessons and discount")),
            (RecalculateMode.MANUAL, _("Set the sum by hand")),
        ],
        widget=forms.RadioSelect,
        initial=RecalculateMode.RULE,
    )
    amount = SumField(label=_("Sum, UZS"), required=False)
    reason = forms.CharField(label=_("Reason"), max_length=200)

    def __init__(self, *args, by_rule: bool = True, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        if not by_rule:  # an archived group: only a sum by hand (S7-API-02)
            self.fields["mode"].choices = [
                c for c in self.fields["mode"].choices if c[0] == RecalculateMode.MANUAL
            ]
            self.fields["mode"].initial = RecalculateMode.MANUAL

    def clean(self):
        data = super().clean()
        if data.get("mode") == RecalculateMode.MANUAL and data.get("amount") is None:
            self.add_error("amount", _("Enter the new sum."))
        return data

    def new_amount(self) -> int | None:
        if self.cleaned_data["mode"] == RecalculateMode.MANUAL:
            return self.cleaned_data["amount"]
        return None


class PaymentForm(StyledFormMixin, forms.Form):
    amount = SumField(label=_("Sum, UZS"), min_value=1)
    paid_on = forms.DateField(
        label=_("Date"),
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )
    method = forms.ChoiceField(
        label=_("Payment method"),
        choices=PaymentMethod.choices,
        initial=PaymentMethod.CASH,
        widget=forms.RadioSelect,
    )
    comment = forms.CharField(label=_("Comment"), required=False, max_length=200)
