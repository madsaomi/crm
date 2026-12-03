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
"""

from __future__ import annotations

import datetime
from functools import cached_property
from typing import Any

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Count, Model, Prefetch, Q, QuerySet, Sum
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest, HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.text import capfirst
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext
from django.views import View
from django.views.generic import FormView, TemplateView

from apps.attendance.realtime import attendance_topic
from apps.catalog.choices import branch_choices
from apps.core.money import format_sum
from apps.core.months import shift_month
from apps.core.versions import EditVersion
from apps.groups.models import Enrollment, Group
from apps.groups.policy import visible_groups
from apps.realtime.topics import topic_for
from apps.students.models import Student
from apps.students.policy import can_see_contacts
from apps.ui.exports import ExcelExportMixin
from apps.ui.forms import add_validation_error
from apps.ui.listing import Column, ListFilter, RowAction
from apps.ui.versions import VersionedFormMixin
from apps.ui.views import (
    FilteredListView,
    ReadRequiredMixin,
    RestoreView,
    ScreenMixin,
    SectionAccessMixin,
    WriteRequiredMixin,
    list_total,
    redirect_back,
    safe_next_url,
)

from . import links, services
from .balances import student_balance, with_balance
from .discounts import family_discount_notice
from .forms import (
    ArchiveForm,
    BillingMonthForm,
    DiscountForm,
    GroupChargesMonthForm,
    PaymentForm,
    RecalculateForm,
)
from .models import Charge, Discount, DiscountKind, Payment, PaymentMethod
from .policy import MONEY_ROLES, RESTORE_ROLES
from .realtime import debtors_topic, money_topic
from .tables import group_charges_table


class BillingSection(SectionAccessMixin, ScreenMixin):
    """Shared by every money screen: administrators and managers only."""

    model = Student
    section_key = "billing"
    list_url_name = "billing:debtor_list"
    read_roles = MONEY_ROLES
    write_roles = MONEY_ROLES
    restore_roles = RESTORE_ROLES


def _first_error(form) -> str:
    return next(iter(form.errors.values()))[0]


def _back(request: HttpRequest, fallback: str) -> str:
    """The posted or linked ``next`` when it is a page of this site, else ``fallback``."""
    return safe_next_url(request, request.POST.get("next") or request.GET.get("next")) or fallback


def _go_back(request: HttpRequest, fallback: str) -> HttpResponse:
    """Back to ``next`` (or ``fallback``); ``HX-Redirect`` for HTMX (a row action's ``hx-post``)."""
    return redirect_back(request, _back(request, fallback), keep_query=False)


def _bad_input(message: str) -> HttpResponse:
    """A malformed request: 400, and HTMX leaves the page as it is."""
    response = HttpResponseBadRequest(message)
    response["HX-Reswap"] = "none"
    return response


def _report_refusal(request: HttpRequest, error: ValidationError) -> None:
    for message in error.messages:
        messages.error(request, message)


def _visible_groups(user) -> QuerySet:
    return visible_groups(Group.all_objects.all(), user)


# --- a group's charges ----------------------------------------------------------


class GroupScreen(BillingSection):
    # The header marks «Groups» on a group's money pages, as on its attendance sheet.
    section_key = "groups"
    request: HttpRequest
    kwargs: dict[str, Any]

    def scoped_group(self, pk: int) -> Group:
        groups = Group.all_objects.select_related("teacher", "level")
        return get_object_or_404(visible_groups(groups, self.request.user), pk=pk)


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


class EnrollmentScreen(BillingSection):
    request: HttpRequest
    kwargs: dict[str, Any]

    @cached_property
    def enrollment(self) -> Enrollment:
        enrollments = Enrollment.objects.filter(
            group__in=_visible_groups(self.request.user)
        ).select_related("student", "group__teacher", "group__level")
        return get_object_or_404(enrollments, pk=self.kwargs["pk"])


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


# --- forms ------------------------------------------------------------------------


class BillingFormView(BillingSection, WriteRequiredMixin, FormView):
    """A money form: back to ``?next=`` (a card) or the given page after saving."""

    template_name = "billing/form.html"

    def load(self) -> object:
        """The record the form is about (404 before the form is shown)."""
        raise NotImplementedError

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        self.load()
        return super().get(request, *args, **kwargs)

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        self.load()
        return super().post(request, *args, **kwargs)

    def fallback_url(self) -> str:
        raise NotImplementedError

    def get_success_url(self) -> str:
        return _back(self.request, self.fallback_url())

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["cancel_url"] = self.get_success_url()
        context.setdefault("intro", [])
        return context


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


# --- restoring (administrators) ----------------------------------------------------


class ChargeRestoreView(BillingSection, RestoreView):
    """The shared ``RestoreView`` (administrators) through ``services.restore_charge``,
    which locks in order and clears the reason (S7-OOD-12); back to the card (``next``)."""

    model: type[Model] = Charge

    def restore_record(self, obj: Charge) -> bool:
        return services.restore_charge(obj, by=self.request.user)


class PaymentRestoreView(BillingSection, RestoreView):
    """As ``ChargeRestoreView``, through ``services.restore_payment``."""

    model: type[Model] = Payment

    def restore_record(self, obj: Payment) -> bool:
        return services.restore_payment(obj, by=self.request.user)


# --- debtors ----------------------------------------------------------------------

# The «debt from» filter, in sums.
DEBT_THRESHOLDS = (100_000, 500_000, 1_000_000, 3_000_000)


def _group_choices(user) -> list[tuple[int, str]]:
    groups = visible_groups(Group.objects.all(), user).select_related("teacher", "level")
    return [(group.pk, str(group)) for group in groups.order_by("start_time", "pk")]


def _debt_choices(user) -> list[tuple[int, str]]:
    return [
        (threshold, _("from %(sum)s") % {"sum": format_sum(threshold)})
        for threshold in DEBT_THRESHOLDS
    ]


def _studies_in_branch(value: str) -> Q:
    return Q(enrollments__archived_at__isnull=True, enrollments__group__room__branch=value)


def _studies_in_group(value: str) -> Q:
    return Q(enrollments__archived_at__isnull=True, enrollments__group=value)


PAYMENT_FILTER_MONTHS = 12  # this month and the eleven before it


def _payment_months(user) -> list[tuple[str, str]]:
    this_month = timezone.localdate().replace(day=1)
    months = (shift_month(this_month, -back) for back in range(PAYMENT_FILTER_MONTHS))
    return [(f"{first:%Y-%m}", capfirst(date_format(first, "F Y"))) for first in months if first]


def _paid_in_month(value: str) -> Q:
    first = datetime.date.fromisoformat(f"{value}-01")
    after = shift_month(first, 1)
    return Q(paid_on__gte=first) & (Q(paid_on__lt=after) if after else Q())


def _debt_at_least(value: str) -> Q:
    return Q(balance__lte=-int(value))


def _groups_label(student: Student) -> str:
    return ", ".join(str(e.group) for e in student.active_enrollments) or "—"


def _debt_label(student: Student) -> str:
    return format_sum(-student.balance)


def _contact_label(student: Student) -> str:
    contact = student.primary_contact  # prefetched in the list
    return str(contact) if contact is not None else "—"


# Working the list means phoning people: the number to call is in the row
# (tap-to-call, the students list's cell); the export gets the plain text.
DEBTOR_CONTACT = Column(
    label=gettext_lazy("Primary contact"),
    value=_contact_label,
    nowrap=True,
    template_name="students/contact_cell.html",
)


class DebtorListView(ExcelExportMixin, BillingSection, FilteredListView):
    """Students whose balance is below zero, the largest debt first.

    The branch and group filters choose students (any of their enrollments);
    the debt shown is always the student's whole balance (``balances``).
    ASSUMPTION(Q-14): an archived student who owes is listed too, muted with
    the «Archived» badge (the shared row badge).
    """

    nav_key = "debtors"
    export_url_name = "billing:debtor_export"
    export_section = "billing.debtors"
    live_fragments = {"live-list": "ui/list_rows.html"}
    filters = (
        ListFilter(
            param="branch",
            label=gettext_lazy("Branch"),
            lookup=_studies_in_branch,
            choices=branch_choices,
        ),
        ListFilter(
            param="group",
            label=gettext_lazy("Group"),
            lookup=_studies_in_group,
            choices=_group_choices,
        ),
        ListFilter(
            param="debt",
            label=gettext_lazy("Debt"),
            lookup=_debt_at_least,
            choices=_debt_choices,
        ),
    )
    columns = (
        Column(
            label=gettext_lazy("Student"),
            value="full_name",
            link=Student.get_absolute_url,
            sort="last_name",
        ),
        Column(label=gettext_lazy("Groups"), value=_groups_label),
        Column(
            label=gettext_lazy("Debt"),
            value=_debt_label,
            sort="balance",
            numeric=True,
            template_name="billing/debt_cell.html",
        ),
        # Last, so ``?sort=2`` (by debt) in saved views and links keeps its meaning.
        DEBTOR_CONTACT,
    )
    search_fields = ("last_name", "first_name", "middle_name")
    empty_text = gettext_lazy("Nobody owes money.")

    def get_row_actions(self) -> tuple[RowAction, ...]:
        # Receive the payment right from the list (a modal); back here afterwards.
        back = reverse("billing:debtor_list")
        return (
            RowAction(
                label=gettext_lazy("Receive payment"),
                url_for=lambda student: links.payment_url(student.pk, next_url=back),
                modal=True,
            ),
        )

    def get_base_queryset(self) -> QuerySet:
        active = Enrollment.objects.active().select_related("group__teacher", "group__level")
        queryset = (
            with_balance(Student.all_objects.all())
            .filter(balance__lt=0)
            .prefetch_related(
                Prefetch("enrollments", queryset=active, to_attr="active_enrollments")
            )
            .order_by("balance", "last_name", "first_name", "pk")
        )
        if can_see_contacts(self.request.user):
            queryset = queryset.prefetch_related("contacts")
        return queryset

    def get_base_columns(self) -> tuple[Column, ...]:
        # Every money role sees phones today; the contacts rule still decides,
        # so a change to either policy cannot leak a number here.
        if can_see_contacts(self.request.user):
            return self.columns
        return tuple(column for column in self.columns if column is not DEBTOR_CONTACT)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["page_title"] = _("Debtors")
        context["realtime_list_topic"] = debtors_topic()
        # Everyone the filters chose, not only this page.
        totals = self.object_list.aggregate(people=Count("pk"), owed=Sum("balance", default=0))
        people = totals["people"]
        context["list_footer"] = "ui/total_footer.html"
        context["list_total"] = list_total(
            context["headers"],
            _("Debt"),
            label=ngettext("Total: %(people)s debtor", "Total: %(people)s debtors", people)
            % {"people": people},
            value=format_sum(-totals["owed"]),
            style="text-danger",
        )
        return context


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
