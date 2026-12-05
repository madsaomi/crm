"""Charges of a group or an enrollment: the month's list, charging, recalculating,
cancelling and restoring."""

from __future__ import annotations

import datetime
from functools import cached_property
from typing import Any

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Model
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest, HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic import TemplateView

from apps.attendance.realtime import attendance_topic
from apps.core.money import format_sum
from apps.core.months import shift_month
from apps.core.versions import EditVersion
from apps.realtime.topics import topic_for
from apps.ui.forms import ArchiveForm, add_validation_error
from apps.ui.versions import VersionedFormMixin
from apps.ui.views import ReadRequiredMixin, RestoreView, WriteRequiredMixin

from .. import links, services
from ..forms import BillingMonthForm, GroupChargesMonthForm, RecalculateForm
from ..models import Charge
from ..realtime import money_topic
from ..tables import group_charges_table
from .base import (
    BillingFormView,
    BillingSection,
    EnrollmentScreen,
    GroupScreen,
    _bad_input,
    _first_error,
    _go_back,
    _report_refusal,
    _visible_groups,
)


class GroupChargesView(GroupScreen, ReadRequiredMixin, TemplateView):
    """The charges of one group and month (``?month=YYYY-MM``, default: this month)."""

    template_name = "billing/group_charges.html"
    live_fragments = {"group-charges": "billing/group_charges_fragment.html"}

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        self.group = self.scoped_group(kwargs["pk"])
        if "month" in request.GET:
            form = GroupChargesMonthForm(request.GET)
            if not form.is_valid():
                return HttpResponseBadRequest(_first_error(form))
            self.month = form.cleaned_data["month"]
        else:
            self.month = timezone.localdate().replace(day=1)
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        group, month = self.group, self.month
        here = self.request.get_full_path()
        can_change = self.can_write(self.request.user)
        previous, following = shift_month(month, -1), shift_month(month, 1)
        context.update(
            page_title=_("Charges: %(group)s") % {"group": group},
            money_topic=money_topic(group),
            group_topic=topic_for(group),
            attendance_topic=attendance_topic(group),
            group=group,
            table=group_charges_table(group, month, can_change=can_change),
            can_charge=can_change and not group.is_archived,
            has_actions=can_change,
            charge_month_url=links.charge_month_url(group.pk),
            prev_month_url=links.group_charges_url(group.pk, previous) if previous else None,
            next_month_url=links.group_charges_url(group.pk, following) if following else None,
            back_url=group.get_absolute_url(),
            next=here,
        )
        return context


class ChargeActionMixin:
    """The one way a charging POST reads its month (``billing_month`` in the body)."""

    request: HttpRequest

    def posted_month(self) -> datetime.date | HttpResponse:
        form = BillingMonthForm(self.request.POST)
        if not form.is_valid():
            return _bad_input(_first_error(form))
        return form.cleaned_data["billing_month"]


class ChargeMonthView(ChargeActionMixin, GroupScreen, WriteRequiredMixin, View):
    """POST ``billing_month``: charge the group's enrollments for that month."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        group = self.scoped_group(pk)
        month = self.posted_month()
        if isinstance(month, HttpResponse):
            return month
        try:
            run = services.charge_month(group, billing_month=month, by=request.user)
        except ValidationError as error:
            _report_refusal(request, error)
        else:
            label = f"{month:%m.%Y}"
            if run.created:
                messages.success(
                    request,
                    _("Charged for %(month)s: %(count)s student(s).")
                    % {"month": label, "count": len(run.created)},
                )
            elif run.transfers:
                pass  # «everyone» would be untrue while transfers wait (S7-API-12)
            elif run.existing:
                messages.info(
                    request, _("Everyone is already charged for %(month)s.") % {"month": label}
                )
            else:  # nobody studies in the group that month (S7-API-20)
                messages.info(
                    request,
                    _("Nobody studies in the group in %(month)s: there is nobody to charge.")
                    % {"month": label},
                )
            if run.transfers:
                # ASSUMPTION(Q-09): transfers this month are left for the manager.
                messages.warning(
                    request,
                    _(
                        "Transferred this month, not charged automatically: %(names)s. "
                        "Check their charges."
                    )
                    % {"names": ", ".join(str(e.student) for e in run.transfers)},
                )
        return _go_back(request, links.group_charges_url(group.pk, month))


class ChargeEnrollmentView(ChargeActionMixin, EnrollmentScreen, WriteRequiredMixin, View):
    """POST ``billing_month``: charge one enrollment for the month — also a
    transfer in its first month (ASSUMPTION(Q-09))."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        enrollment = self.enrollment
        month = self.posted_month()
        if isinstance(month, HttpResponse):
            return month
        try:
            charge = services.charge_enrollment(enrollment, billing_month=month, by=request.user)
        except ValidationError as error:
            _report_refusal(request, error)
        else:
            messages.success(
                request,
                _("%(student)s charged for %(month)s: %(sum)s.")
                % {
                    "student": enrollment.student,
                    "month": f"{month:%m.%Y}",
                    "sum": format_sum(charge.amount),
                },
            )
        return _go_back(request, links.group_charges_url(enrollment.group_id, month))


class ChargeFormView(VersionedFormMixin, BillingFormView):
    """A form about one charge of a group the reader may see (not cancelled)."""

    @cached_property
    def charge(self) -> Charge:
        manager = Charge.all_objects if self.request.method == "POST" else Charge.objects
        charges = manager.filter(
            enrollment__group__in=_visible_groups(self.request.user)
        ).select_related(
            "enrollment__student", "enrollment__group__teacher", "enrollment__group__level"
        )
        return get_object_or_404(charges, pk=self.kwargs["pk"])

    def get_edit_record(self, form):
        return self.charge

    def load(self) -> Charge:
        return self.charge

    def fallback_url(self) -> str:
        charge = self.charge
        return links.group_charges_url(charge.enrollment.group_id, charge.billing_month)

    def charge_intro(self) -> list[str]:
        charge = self.charge
        return [
            _("%(student)s · %(group)s")
            % {"student": charge.enrollment.student, "group": charge.enrollment.group},
            _("Month %(month)s: %(lessons)s lesson(s), now %(sum)s.")
            % {
                "month": f"{charge.billing_month:%m.%Y}",
                "lessons": charge.lessons,
                "sum": format_sum(charge.amount),
            },
        ]


class RecalculateChargeView(ChargeFormView):
    form_class = RecalculateForm

    def get_form_kwargs(self) -> dict[str, Any]:
        # By the rule needs an open group; by hand works in an archived one (S7-API-02).
        by_rule = not self.charge.enrollment.group.is_archived
        return {**super().get_form_kwargs(), "by_rule": by_rule}

    def get_initial(self) -> dict[str, Any]:
        return {"amount": self.charge.amount}

    def form_valid(self, form: RecalculateForm) -> HttpResponse:
        charge = self.charge
        old, had_trial = charge.amount, charge.trial
        try:
            charge = services.recalculate_charge(
                charge,
                amount=form.new_amount(),
                reason=form.cleaned_data["reason"],
                by=self.request.user,
                version=EditVersion.from_form(form),
            )
        except ValidationError as error:
            add_validation_error(form, error)
            return self.form_invalid(form)
        messages.success(
            self.request,
            _("Charge recalculated: %(old)s → %(new)s.")
            % {"old": format_sum(old), "new": format_sum(charge.amount)},
        )
        if had_trial and not charge.trial:  # the student may no longer have one (S7-OOD-17)
            messages.info(
                self.request,
                _("The charge no longer has the trial lesson: the student may not have one."),
            )
        return HttpResponseRedirect(self.get_success_url())

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context.update(
            page_title=_("Recalculate charge %(month)s")
            % {"month": f"{self.charge.billing_month:%m.%Y}"},
            intro=self.charge_intro(),
        )
        return context


class ArchiveChargeView(ChargeFormView):
    """Cancel a charge made by mistake, with a reason (S7-API-01)."""

    form_class = ArchiveForm

    def form_valid(self, form: ArchiveForm) -> HttpResponse:
        try:
            cancelled = services.archive_charge(
                self.charge,
                reason=form.cleaned_data["archive_reason"],
                by=self.request.user,
                version=EditVersion.from_form(form),
            )
        except ValidationError as error:
            add_validation_error(form, error)
            return self.form_invalid(form)
        messages.success(self.request, _("Charge cancelled."))
        if cancelled.charge.trial:
            self.report_freed_trial(cancelled)
        return HttpResponseRedirect(self.get_success_url())

    def report_freed_trial(self, cancelled: services.ArchivedCharge) -> None:
        """The trial lesson is free again: say which month should take it —
        the first billing month the service found (S7-API-16, S7-OOD-22)."""
        month = cancelled.trial_month
        if month is None:
            message = _("The trial lesson is freed: the next charge of the student will take it.")
        elif cancelled.trial_month_charged:
            message = _("The trial lesson is freed: recalculate %(month)s.") % {
                "month": f"{month:%m.%Y}"
            }
        else:
            message = _("The trial lesson is freed: charge %(month)s.") % {
                "month": f"{month:%m.%Y}"
            }
        messages.warning(self.request, message)  # asks for an action

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context.update(
            page_title=_("Cancel charge %(month)s")
            % {"month": f"{self.charge.billing_month:%m.%Y}"},
            intro=[
                *self.charge_intro(),
                # What «Cancel» is for, against «Recalculate» (item 5 of review 3).
                _(
                    "Cancel if the charge is a mistake. If the month took place but you "
                    "forgive or write it off, recalculate it with a reason instead."
                ),
            ],
            submit_label=_("Cancel the charge"),
            submit_style="btn-danger",
            cancel_label=_("Back"),
        )
        return context


class ChargeRestoreView(BillingSection, RestoreView):
    """The shared ``RestoreView`` (administrators) through ``services.restore_charge``,
    which locks in order and clears the reason (S7-OOD-12); back to the card (``next``)."""

    model: type[Model] = Charge

    def restore_record(self, obj: Charge) -> bool:
        return services.restore_charge(obj, by=self.request.user)
