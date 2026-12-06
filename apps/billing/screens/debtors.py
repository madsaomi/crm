"""The debtors list: students whose balance is below zero."""

from __future__ import annotations

from typing import Any

from django.db.models import Count, Prefetch, Q, QuerySet, Sum
from django.urls import reverse
from django.utils.translation import gettext_lazy, ngettext

from apps.catalog.choices import branch_choices
from apps.core.money import format_sum
from apps.groups.models import Enrollment, Group
from apps.groups.policy import visible_groups
from apps.students.models import Student
from apps.students.policy import can_see_contacts
from apps.ui.exports import ExcelExportMixin
from apps.ui.listing import Column, ListFilter, RowAction
from apps.ui.views import FilteredListView, list_total

from .. import links
from ..balances import with_balance
from ..realtime import debtors_topic
from .base import BillingSection

# The «debt from» filter, in sums.
DEBT_THRESHOLDS = (100_000, 500_000, 1_000_000, 3_000_000)


def _group_choices(user) -> list[tuple[int, str]]:
    groups = visible_groups(Group.objects.all(), user).select_related("teacher", "level")
    return [(group.pk, str(group)) for group in groups.order_by("start_time", "pk")]


def _debt_choices(user) -> list[tuple[int, str]]:
    return [
        (threshold, gettext_lazy("from %(sum)s") % {"sum": format_sum(threshold)})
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
        context["page_title"] = gettext_lazy("Debtors")
        context["realtime_list_topic"] = debtors_topic()
        # Everyone the filters chose, not only this page.
        totals = self.object_list.aggregate(people=Count("pk"), owed=Sum("balance", default=0))
        people = totals["people"]
        context["list_footer"] = "ui/total_footer.html"
        context["list_total"] = list_total(
            context["headers"],
            gettext_lazy("Debt"),
            label=ngettext("Total: %(people)s debtor", "Total: %(people)s debtors", people)
            % {"people": people},
            value=format_sum(-totals["owed"]),
            style="text-danger",
        )
        return context
