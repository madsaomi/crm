"""Money screens: a group's charges by month, charging, recalculation,
discounts, payments and the debtors list.

Every screen shares ``BillingSection``: only administrators and managers
open them (``policy.MONEY_ROLES``); a teacher or a supporter gets a 403 on
every one, and an anonymous visitor the sign-in page. Changes go through
``services``; a refusal is shown next to the field it names, or as a
message on the page the action came from.
"""

from __future__ import annotations

from functools import cached_property
from typing import Any

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Prefetch, Q, QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest, HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views import View
from django.views.generic import FormView, TemplateView

from apps.attendance.months import shift_month
from apps.catalog.choices import branch_choices
from apps.core.money import format_sum
from apps.groups.models import Enrollment, Group
from apps.groups.policy import visible_groups
from apps.students.models import Student
from apps.ui.forms import add_validation_error
from apps.ui.listing import Column, ListFilter
from apps.ui.views import (
    FilteredListView,
    ReadRequiredMixin,
    ScreenMixin,
    SectionAccessMixin,
    WriteRequiredMixin,
    redirect_back,
    safe_next_url,
)

from . import links, services
from .balances import with_balance
from .discounts import family_discount_notice
from .forms import (
    BillingMonthForm,
    DiscountForm,
    GroupChargesMonthForm,
    PaymentForm,
    RecalculateForm,
)
from .models import Charge, Discount, DiscountKind, PaymentMethod
from .policy import MONEY_ROLES
from .tables import group_charges_table


class BillingSection(SectionAccessMixin, ScreenMixin):
    """Shared by every money screen: administrators and managers only."""

    model = Student
    section_key = "billing"
    list_url_name = "billing:debtor_list"
    read_roles = MONEY_ROLES
    write_roles = MONEY_ROLES


def _first_error(form) -> str:
    return next(iter(form.errors.values()))[0]


def _back(request: HttpRequest, fallback: str) -> str:
    """The posted or linked ``next`` when it is a page of this site, else ``fallback``."""
    return safe_next_url(request, request.POST.get("next") or request.GET.get("next")) or fallback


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
        previous, following = shift_month(month, -1), shift_month(month, 1)
        context.update(
            page_title=_("Charges: %(group)s") % {"group": group},
            group=group,
            table=group_charges_table(group, month),
            can_charge=self.can_write(self.request.user) and not group.is_archived,
            charge_month_url=links.charge_month_url(group.pk),
            prev_month_url=links.group_charges_url(group.pk, previous) if previous else None,
            next_month_url=links.group_charges_url(group.pk, following) if following else None,
            back_url=group.get_absolute_url(),
            next=self.request.get_full_path(),
        )
        return context


class ChargeMonthView(GroupScreen, WriteRequiredMixin, View):
    """POST ``billing_month``: charge the group's enrollments for that month."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        group = self.scoped_group(pk)
        form = BillingMonthForm(request.POST)
        if not form.is_valid():
            messages.error(request, _first_error(form))
            return redirect_back(
                request, _back(request, group.get_absolute_url()), keep_query=False
            )
        month = form.cleaned_data["billing_month"]
        try:
            run = services.charge_month(group, billing_month=month, by=request.user)
        except ValidationError as error:
            for message in error.messages:
                messages.error(request, message)
        else:
            label = f"{month:%m.%Y}"
            if run.created:
                messages.success(
                    request,
                    _("Charged for %(month)s: %(count)s student(s).")
                    % {"month": label, "count": len(run.created)},
                )
            else:
                messages.info(
                    request, _("Everyone is already charged for %(month)s.") % {"month": label}
                )
            if run.transfers:
                # ASSUMPTION(Q-09): transfers this month are left for the manager.
                messages.info(
                    request,
                    _(
                        "Transferred this month, not charged automatically: %(names)s. "
                        "Check their charges."
                    )
                    % {"names": ", ".join(str(e.student) for e in run.transfers)},
                )
        return redirect_back(
            request, _back(request, links.group_charges_url(group.pk, month)), keep_query=False
        )


class EnrollmentScreen(BillingSection):
    request: HttpRequest
    kwargs: dict[str, Any]

    @cached_property
    def enrollment(self) -> Enrollment:
        groups = visible_groups(Group.all_objects.all(), self.request.user)
        enrollments = Enrollment.objects.filter(group__in=groups).select_related(
            "student", "group__teacher", "group__level"
        )
        return get_object_or_404(enrollments, pk=self.kwargs["pk"])


class ChargeEnrollmentView(EnrollmentScreen, WriteRequiredMixin, View):
    """POST (``?month=YYYY-MM``): charge one enrollment for the month — also a
    transfer in its first month (ASSUMPTION(Q-09))."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        enrollment = self.enrollment
        form = GroupChargesMonthForm(request.GET)
        if not form.is_valid():
            response = HttpResponseBadRequest(_first_error(form))
            response["HX-Reswap"] = "none"
            return response
        month = form.cleaned_data["month"]
        try:
            charge = services.charge_enrollment(enrollment, billing_month=month, by=request.user)
        except ValidationError as error:
            for message in error.messages:
                messages.error(request, message)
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
        return redirect_back(
            request,
            _back(request, links.group_charges_url(enrollment.group_id, month)),
            keep_query=False,
        )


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
        return context


class RecalculateChargeView(BillingFormView):
    form_class = RecalculateForm

    @cached_property
    def charge(self) -> Charge:
        groups = visible_groups(Group.all_objects.all(), self.request.user)
        charges = Charge.objects.filter(enrollment__group__in=groups).select_related(
            "enrollment__student", "enrollment__group__teacher", "enrollment__group__level"
        )
        return get_object_or_404(charges, pk=self.kwargs["pk"])

    def load(self) -> Charge:
        return self.charge

    def fallback_url(self) -> str:
        charge = self.charge
        return links.group_charges_url(charge.enrollment.group_id, charge.billing_month)

    def get_initial(self) -> dict[str, Any]:
        return {"amount": self.charge.amount}

    def form_valid(self, form: RecalculateForm) -> HttpResponse:
        charge = self.charge
        old = charge.amount
        try:
            charge = services.recalculate_charge(
                charge,
                amount=form.new_amount(),
                reason=form.cleaned_data["reason"],
                by=self.request.user,
            )
        except ValidationError as error:
            add_validation_error(form, error)
            return self.form_invalid(form)
        messages.success(
            self.request,
            _("Charge recalculated: %(old)s → %(new)s.")
            % {"old": format_sum(old), "new": format_sum(charge.amount)},
        )
        return HttpResponseRedirect(self.get_success_url())

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        charge = self.charge
        intro = [
            _("%(student)s · %(group)s")
            % {"student": charge.enrollment.student, "group": charge.enrollment.group},
            _("Month %(month)s: %(lessons)s lesson(s), now %(sum)s.")
            % {
                "month": f"{charge.billing_month:%m.%Y}",
                "lessons": charge.lessons,
                "sum": format_sum(charge.amount),
            },
        ]
        context.update(
            page_title=_("Recalculate charge %(month)s")
            % {"month": f"{charge.billing_month:%m.%Y}"},
            intro=intro,
        )
        return context


class DiscountView(EnrollmentScreen, BillingFormView):
    """Set (or change) the one discount of an enrollment."""

    form_class = DiscountForm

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
        notice = family_discount_notice(enrollment, self.discount)
        context.update(
            page_title=_("Discount: %(student)s") % {"student": enrollment.student},
            intro=[str(enrollment.group)],
            notice=notice,
        )
        return context


class RemoveDiscountView(EnrollmentScreen, WriteRequiredMixin, View):
    http_method_names = ["post"]

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        enrollment = self.enrollment
        if services.remove_discount(enrollment, by=request.user):
            messages.success(request, _("Discount removed."))
        return redirect_back(
            request, _back(request, enrollment.student.get_absolute_url()), keep_query=False
        )


class PaymentCreateView(BillingFormView):
    form_class = PaymentForm

    @cached_property
    def student(self) -> Student:
        return get_object_or_404(Student.objects.all(), pk=self.kwargs["pk"])

    def load(self) -> Student:
        return self.student

    def fallback_url(self) -> str:
        return self.student.get_absolute_url()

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
        messages.success(
            self.request, _("Payment received: %(sum)s.") % {"sum": payment.amount_display}
        )
        return HttpResponseRedirect(self.get_success_url())

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context.update(
            page_title=_("Receive payment: %(student)s") % {"student": self.student}, intro=[]
        )
        return context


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


def _debt_at_least(value: str) -> Q:
    return Q(balance__lte=-int(value))


def _groups_label(student: Student) -> str:
    return ", ".join(str(e.group) for e in student.active_enrollments) or "—"


def _debt_label(student: Student) -> str:
    return format_sum(-student.balance)


class DebtorListView(BillingSection, FilteredListView):
    """Students whose balance is below zero, the largest debt first.

    The branch and group filters choose students (any of their enrollments);
    the debt shown is always the student's whole balance (``balances``).
    """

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
        Column(label=gettext_lazy("Student"), value="full_name", link=Student.get_absolute_url),
        Column(label=gettext_lazy("Groups"), value=_groups_label),
        Column(label=gettext_lazy("Debt"), value=_debt_label),
    )
    search_fields = ("last_name", "first_name", "middle_name")
    empty_text = gettext_lazy("Nobody owes money.")

    def get_base_queryset(self) -> QuerySet:
        active = Enrollment.objects.active().select_related("group__teacher", "group__level")
        return (
            with_balance(Student.objects.all())
            .filter(balance__lt=0)
            .prefetch_related(
                Prefetch("enrollments", queryset=active, to_attr="active_enrollments")
            )
            .order_by("balance", "last_name", "first_name", "pk")
        )

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["page_title"] = _("Debtors")
        return context
