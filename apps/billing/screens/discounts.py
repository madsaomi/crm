"""Discounts of an enrollment: setting, changing and removing."""

from __future__ import annotations

from functools import cached_property
from typing import Any

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.utils.translation import gettext as _
from django.views import View

from apps.core.versions import EditVersion
from apps.groups.models import Enrollment
from apps.ui.forms import add_validation_error
from apps.ui.versions import VersionedFormMixin
from apps.ui.views import WriteRequiredMixin

from .. import services
from ..discounts import family_discount_notice
from ..forms import DiscountForm
from ..models import Discount, DiscountKind
from .base import BillingFormView, EnrollmentScreen, _go_back, _report_refusal


class DiscountView(VersionedFormMixin, EnrollmentScreen, BillingFormView):
    """Set (or change) the one discount of an enrollment."""

    form_class = DiscountForm
    version_missing_record = True

    def get_edit_record(self, form):
        return self.discount

    def load(self) -> Enrollment:
        return self.enrollment

    def fallback_url(self) -> str:
        return self.enrollment.student.get_absolute_url()

    @cached_property
    def discount(self) -> Discount | None:
        return Discount.objects.filter(enrollment=self.enrollment).first()

    def get_initial(self) -> dict[str, Any]:
        discount = self.discount
        if discount is None:
            return {}
        return {
            "kind": discount.kind,
            "percent": discount.percent if discount.kind == DiscountKind.PERCENT else None,
            "fixed_price": discount.fixed_price,
            "reason": discount.reason,
        }

    def form_valid(self, form: DiscountForm) -> HttpResponse:
        data = form.cleaned_data
        try:
            services.set_discount(
                self.enrollment,
                kind=DiscountKind(data["kind"]),
                percent=data["percent"],
                fixed_price=data["fixed_price"],
                reason=data["reason"],
                by=self.request.user,
                version=EditVersion.from_form(form),
            )
        except ValidationError as error:
            add_validation_error(form, error)
            return self.form_invalid(form)
        messages.success(
            self.request,
            _("Discount saved. Charges already made keep their sums: recalculate them if needed."),
        )
        return HttpResponseRedirect(self.get_success_url())

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        enrollment = self.enrollment
        context.update(
            page_title=_("Discount: %(student)s") % {"student": enrollment.student},
            intro=[str(enrollment.group)],
            notice=family_discount_notice(enrollment, self.discount),
        )
        return context


class RemoveDiscountView(EnrollmentScreen, WriteRequiredMixin, View):
    http_method_names = ["post"]

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        enrollment = self.enrollment
        try:
            removed = services.remove_discount(enrollment, by=request.user)
        except ValidationError as error:  # e.g. the enrollment archived meanwhile (S7-OOD-14)
            _report_refusal(request, error)
        else:
            if removed:
                messages.success(request, _("Discount removed."))
        return _go_back(request, enrollment.student.get_absolute_url())
