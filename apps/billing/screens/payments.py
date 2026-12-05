"""Payments: receiving, the list, cancelling and restoring."""

from __future__ import annotations

import datetime
from functools import cached_property
from typing import Any

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Model, Q, Sum
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.text import capfirst
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from apps.core.money import format_sum
from apps.core.months import shift_month
from apps.core.versions import EditVersion
from apps.students.models import Student
from apps.ui.exports import ExcelExportMixin
from apps.ui.forms import ArchiveForm, add_validation_error
from apps.ui.listing import Column, ListFilter
from apps.ui.versions import VersionedFormMixin
from apps.ui.views import FilteredListView, RestoreView, list_total

from .. import services
from ..balances import student_balance
from ..forms import PaymentForm
from ..models import Payment, PaymentMethod
from .base import BillingFormView, BillingSection


class PaymentCreateView(BillingFormView):
    form_class = PaymentForm

    @cached_property
    def student(self) -> Student:
        # ASSUMPTION(Q-14): an archived student with a debt can still pay.
        return get_object_or_404(Student.all_objects.all(), pk=self.kwargs["pk"])

    def load(self) -> Student:
        return self.student

    def fallback_url(self) -> str:
        return self.student.get_absolute_url()

    @cached_property
    def debt(self) -> int:
        """What the student owes now (0 when the balance is not below zero)."""
        balance = student_balance(self.student)
        return max(0, balance.charged - balance.paid)

    def get_initial(self) -> dict[str, Any]:
        # The usual case is paying the whole debt; the sum can be changed.
        initial = super().get_initial()
        if self.debt:
            initial["amount"] = self.debt
        return initial

    def form_valid(self, form: PaymentForm) -> HttpResponse:
        data = form.cleaned_data
        try:
            payment = services.register_payment(
                self.student,
                amount=data["amount"],
                paid_on=data["paid_on"],
                method=PaymentMethod(data["method"]),
                comment=data["comment"],
                by=self.request.user,
            )
        except ValidationError as error:
            add_validation_error(form, error)
            return self.form_invalid(form)
        # Who paid and what is left: from the debtors list the next row is a different student.
        balance = student_balance(self.student)
        left = balance.charged - balance.paid
        after = (
            _("Still owes %(sum)s.") % {"sum": format_sum(left)} if left > 0 else _("No debt now.")
        )
        messages.success(
            self.request,
            _("Payment received from %(student)s: %(sum)s.")
            % {"student": self.student.full_name, "sum": payment.amount_display}
            + " "
            + after,
        )
        return HttpResponseRedirect(self.get_success_url())

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["page_title"] = _("Receive payment: %(student)s") % {"student": self.student}
        if self.debt:
            context["intro"] = [_("Debt: %(sum)s") % {"sum": format_sum(self.debt)}]
        return context


class ArchivePaymentView(VersionedFormMixin, BillingFormView):
    """Cancel a payment entered by mistake, with a reason (S7-API-01)."""

    form_class = ArchiveForm

    @cached_property
    def payment(self) -> Payment:
        payments = Payment.all_objects if self.request.method == "POST" else Payment.objects
        return get_object_or_404(payments.select_related("student"), pk=self.kwargs["pk"])

    def get_edit_record(self, form):
        return self.payment

    def load(self) -> Payment:
        return self.payment

    def fallback_url(self) -> str:
        return self.payment.student.get_absolute_url()

    def form_valid(self, form: ArchiveForm) -> HttpResponse:
        try:
            services.archive_payment(
                self.payment,
                reason=form.cleaned_data["archive_reason"],
                by=self.request.user,
                version=EditVersion.from_form(form),
            )
        except ValidationError as error:
            add_validation_error(form, error)
            return self.form_invalid(form)
        messages.success(self.request, _("Payment cancelled."))
        return HttpResponseRedirect(self.get_success_url())

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        payment = self.payment
        context.update(
            page_title=_("Cancel payment: %(payment)s") % {"payment": payment},
            intro=[str(payment.student), payment.get_method_display()],
            submit_label=_("Cancel the payment"),
            submit_style="btn-danger",
            cancel_label=_("Back"),
        )
        return context


class PaymentRestoreView(BillingSection, RestoreView):
    """The shared ``RestoreView`` (administrators), through ``services.restore_payment``."""

    model: type[Model] = Payment

    def restore_record(self, obj: Payment) -> bool:
        return services.restore_payment(obj, by=self.request.user)


PAYMENT_FILTER_MONTHS = 12  # this month and the eleven before it


def _payment_months(user) -> list[tuple[str, str]]:
    this_month = timezone.localdate().replace(day=1)
    months = (shift_month(this_month, -back) for back in range(PAYMENT_FILTER_MONTHS))
    return [(f"{first:%Y-%m}", capfirst(date_format(first, "F Y"))) for first in months if first]


def _paid_in_month(value: str) -> Q:
    first = datetime.date.fromisoformat(f"{value}-01")
    after = shift_month(first, 1)
    return Q(paid_on__gte=first) & (Q(paid_on__lt=after) if after else Q())


class PaymentListView(ExcelExportMixin, BillingSection, FilteredListView):
    model = Payment
    list_url_name = "billing:payment_list"
    nav_key = "payments"
    export_url_name = "billing:payment_export"
    select_related = ("student", "received_by")
    search_fields = ("student__last_name", "student__first_name", "student__middle_name")
    filters = (
        ListFilter(
            param="month",
            label=gettext_lazy("Month"),
            lookup=_paid_in_month,
            choices=_payment_months,
        ),
        ListFilter(
            param="method",
            label=gettext_lazy("Payment method"),
            lookup="method",
            choices=lambda user: PaymentMethod.choices,
        ),
    )
    columns = (
        Column(
            label=gettext_lazy("Payment date"),
            value="paid_on",
            template_name="billing/payment_date_cell.html",
        ),
        Column(
            label=gettext_lazy("Student"),
            value="student",
            link=lambda p: p.student.get_absolute_url(),
            nowrap=True,
        ),
        Column(label=gettext_lazy("Amount"), value="amount_display", sort="amount", numeric=True),
        Column(
            label=gettext_lazy("Payment method"),
            value=lambda p: p.get_method_display(),
            sort="method",
        ),
        Column(
            label=gettext_lazy("Received by"),
            value=lambda p: p.received_by or "—",
            sort="received_by__last_name",
            nowrap=True,
        ),
        Column(label=gettext_lazy("Comment"), value="comment"),
    )
    empty_text = gettext_lazy("No payments yet.")

    def get_base_queryset(self):
        return super().get_base_queryset().order_by("-paid_on", "-pk")

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        # Everything the filters chose, not only this page.
        received = self.object_list.aggregate(total=Sum("amount", default=0))["total"]
        context["list_footer"] = "ui/total_footer.html"
        context["list_total"] = list_total(
            context["headers"],
            _("Amount"),
            label=_("Total for the selected filters"),
            value=format_sum(received),
        )
        return context
