from datetime import date

from django.db.models import Q, Sum
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView

from apps.accounts.roles import MONEY_ROLES
from apps.catalog.models import Branch
from apps.core.money import format_sum
from apps.core.months import FIRST_YEAR, LAST_YEAR, supported
from apps.core.versions import EditVersion
from apps.ui.exports import ExcelExportMixin
from apps.ui.listing import Column, ListFilter
from apps.ui.views import (
    ArchivableDetailView,
    ArchivableListView,
    ArchiveView,
    ReadRequiredMixin,
    RestoreView,
    ScreenMixin,
    SectionAccessMixin,
    WriteCreateView,
    WriteUpdateView,
    list_total,
)

from . import services
from .forms import ExpenseForm
from .models import Expense, ExpenseCategory
from .reporting import month_bounds, profit_report


def branch_options():
    return [(str(pk), name) for pk, name in Branch.all_objects.values_list("pk", "name")]


def _expense_branch(value):
    return Q(branch__isnull=True) if value == "center" else Q(branch_id=value)


class ExpenseSection(SectionAccessMixin, ScreenMixin):
    model = Expense
    section_key = "expenses"
    nav_key = "expenses"
    url_prefix = "expenses:expense"
    read_roles = MONEY_ROLES
    write_roles = MONEY_ROLES


class ExpenseListView(ExpenseSection, ExcelExportMixin, ArchivableListView):
    template_name = "expenses/list.html"
    export_url_name = "expenses:expense_export"
    create_label = _("New expense")
    empty_text = _("No expenses for this month.")
    select_related = ("branch", "paid_by")
    columns = (
        Column(
            label=_("Date"),
            value=lambda expense: expense.spent_on.strftime("%d.%m.%Y"),
            link=lambda expense: expense.get_absolute_url(),
            sort="spent_on",
        ),
        Column(
            label=_("Category"),
            value=lambda expense: expense.get_category_display(),
            sort="category",
        ),
        Column(
            label=_("Branch"),
            value=lambda expense: expense.branch or _("Whole center"),
            sort="branch__name",
        ),
        Column(
            label=_("Payment method"),
            value=lambda expense: expense.get_method_display(),
            sort="method",
        ),
        Column(label=_("Entered by"), value="paid_by", sort="paid_by__last_name", nowrap=True),
        Column(label=_("Description"), value="description"),
        Column(label=_("Amount"), value="amount_display", sort="amount", numeric=True),
    )
    filters = (
        ListFilter(
            param="category",
            label=_("Category"),
            lookup="category",
            choices=lambda user: ExpenseCategory.choices,
        ),
        ListFilter(
            param="branch",
            label=_("Branch"),
            lookup=_expense_branch,
            choices=lambda user: [("center", _("Whole center")), *branch_options()],
        ),
    )

    @cached_property
    def month(self):
        raw = self.request.GET.get("month", "")
        if len(raw) == 7:
            try:
                first = date.fromisoformat(f"{raw}-01")
                if supported(first):
                    return first
            except ValueError:
                pass
        return timezone.localdate().replace(day=1)

    def get_saved_view_extra_params(self):
        return {**super().get_saved_view_extra_params(), "month": self.month.isoformat()[:7]}

    def get_base_queryset(self):
        start, end = month_bounds(self.month)
        return super().get_base_queryset().filter(spent_on__gte=start, spent_on__lt=end)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            expense_month=self.month.isoformat()[:7],
            list_footer="ui/total_footer.html",
            list_total=list_total(
                context["headers"],
                _("Amount"),
                label=_("Total for the selected filters"),
                value=format_sum(
                    self.object_list.aggregate(total=Sum("amount", default=0))["total"]
                ),
            ),
        )
        return context

    def get_export_filters(self):
        values, display = super().get_export_filters()
        values["month"] = self.month.isoformat()[:7]
        return values, [{"label": str(_("Month")), "value": values["month"]}, *display]


class ExpenseDetailView(ExpenseSection, ArchivableDetailView):
    template_name = "expenses/detail.html"

    def get_queryset(self):
        return super().get_queryset().select_related("branch", "paid_by")


class ExpenseFormMixin:
    form_class = ExpenseForm

    def save_forms(self, form):
        return services.save_expense(
            form.save(commit=False), by=self.request.user, version=EditVersion.from_form(form)
        )

    def get_success_url(self):
        return self.object.get_absolute_url()


class ExpenseCreateView(ExpenseSection, ExpenseFormMixin, WriteCreateView):
    def get_initial(self):
        return {"spent_on": timezone.localdate()}


class ExpenseUpdateView(ExpenseSection, ExpenseFormMixin, WriteUpdateView):
    def check_version(self, form):
        pass


class ExpenseArchiveView(ExpenseSection, ArchiveView):
    def archive_record(self, obj):
        return services.archive_expense(obj, by=self.request.user)


class ExpenseRestoreView(ExpenseSection, RestoreView):
    def restore_record(self, obj):
        return services.restore_expense(obj, by=self.request.user)


def _display_totals(totals):
    return {
        "received": format_sum(totals.received),
        "spent": format_sum(totals.spent),
        "profit": format_sum(totals.profit),
        "negative": totals.profit < 0,
        "empty": not (totals.received or totals.spent),
    }


class ProfitReportView(ReadRequiredMixin, ScreenMixin, TemplateView):
    read_roles = MONEY_ROLES
    section_key = "expenses"
    nav_key = "profit"
    list_url_name = "expenses:profit_report"
    template_name = "expenses/profit.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        year = timezone.localdate().year
        raw_year = self.request.GET.get("year", "")
        if len(raw_year) == 4 and raw_year.isascii() and raw_year.isdecimal():
            selected_year = int(raw_year)
            if FIRST_YEAR <= selected_year <= LAST_YEAR:
                year = selected_year
        branches = branch_options()
        raw_branch = self.request.GET.get("branch", "")
        branch = raw_branch if raw_branch in dict(branches) else ""
        rows, totals = profit_report(year, int(branch) if branch else None)
        displayed_totals = _display_totals(totals)
        context.update(
            page_title=_("Profit"),
            year=year,
            first_year=FIRST_YEAR,
            last_year=LAST_YEAR,
            branches=branches,
            branch=branch,
            # «Reset» back to this year and the whole center, as on the lists.
            is_filtered=bool(branch) or year != timezone.localdate().year,
            reset_url=self.request.path,
            rows=[
                {
                    "month": row.month,
                    "totals": _display_totals(row.totals),
                    "breakdown": [
                        (category.label, format_sum(total))
                        for category, total in row.categories.items()
                    ],
                }
                for row in rows
            ],
            totals=displayed_totals,
            annual_stats=(
                {
                    "label": _("Received (whole center)"),
                    "value": {"value": displayed_totals["received"]},
                },
                {"label": _("Expenses"), "value": {"value": displayed_totals["spent"]}},
                {
                    "label": _("Profit"),
                    "value": {"value": displayed_totals["profit"], "alert": totals.profit < 0},
                },
            ),
        )
        return context
