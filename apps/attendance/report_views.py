"""The monthly attendance report and its Excel download."""

from dataclasses import replace
from operator import attrgetter
from urllib.parse import urlencode

from django.http import HttpResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView, View

from apps.accounts.models import User
from apps.accounts.roles import Role, is_admin
from apps.catalog.models import Branch, Direction
from apps.core.months import shift_month
from apps.groups.models import Group
from apps.ui.exports import XLSX_TYPE, export_workbook
from apps.ui.listing import Column, ListFilter, render_row
from apps.ui.views import ReadRequiredMixin, ScreenMixin

from .forms import SheetMonthForm
from .links import sheet_url
from .policy import ATTENDANCE_REPORT_ROLES
from .reports import LOW_ATTENDANCE_PERCENT, attendance_report

PERCENT_LABEL = _("Attendance (%)")
PERCENT_TEMPLATE = "attendance/report_percent.html"
GROUP_COLUMNS = (
    Column(label=_("Group"), value=attrgetter("group.name"), sort="group.name"),
    Column(label=_("Teacher"), value=lambda row: str(row.group.teacher), sort="group.teacher"),
    Column(
        label=_("Students at start"),
        value="students_start",
        sort="students_start",
        numeric=True,
    ),
    Column(label=_("Students at end"), value="students_end", sort="students_end", numeric=True),
    Column(
        label=_("Lessons held"),
        value=attrgetter("marks.lessons"),
        sort="marks.lessons",
        numeric=True,
    ),
    Column(
        label=PERCENT_LABEL,
        value=attrgetter("marks.percent"),
        template_name=PERCENT_TEMPLATE,
        badge=lambda row: (
            _("Below %(threshold)s%%") % {"threshold": LOW_ATTENDANCE_PERCENT}
            if row.marks.low
            else None
        ),
        sort="marks.percent",
        numeric=True,
    ),
    Column(
        label=_("Unexcused absences"),
        value=attrgetter("marks.absent"),
        sort="marks.absent",
        numeric=True,
    ),
    Column(
        label=_("Excused absences"),
        value=attrgetter("marks.excused"),
        sort="marks.excused",
        numeric=True,
    ),
    Column(label=_("Students who left"), value="left", sort="left", numeric=True),
)
TEACHER_COLUMNS = (
    Column(label=_("Teacher"), value=lambda row: str(row.teacher)),
    Column(label=_("Groups"), value="groups", numeric=True),
    Column(label=_("Students during month"), value="students", numeric=True),
    Column(
        label=PERCENT_LABEL,
        value=attrgetter("marks.percent"),
        template_name=PERCENT_TEMPLATE,
        numeric=True,
    ),
    Column(label=_("Students who left"), value="left", numeric=True),
)
DEPARTURE_COLUMNS = (
    Column(
        label=_("Student"),
        value=lambda row: str(row.student),
        link=lambda row: row.student.get_absolute_url(),
    ),
    Column(label=_("Group"), value=attrgetter("group.name")),
    Column(label=_("Last day"), value=lambda row: row.end_date.strftime("%d.%m.%Y")),
    Column(label=_("Reason"), value="left_reason"),
)
GROUP_SORTS = {str(index): column.sort for index, column in enumerate(GROUP_COLUMNS)}


class AttendanceReportSelection:
    filters = (
        ListFilter(
            param="branch",
            label=_("Branch"),
            lookup="room__branch_id",
            choices=lambda user: Branch.all_objects.values_list("pk", "name"),
        ),
        ListFilter(
            param="teacher",
            label=_("Teacher"),
            lookup="teacher_id",
            choices=lambda user: [
                (teacher.pk, str(teacher))
                for teacher in User.objects.filter(
                    pk__in=Group.objects.order_by().values("teacher_id")
                ).order_by("first_name", "last_name", "username", "pk")
            ],
        ),
        ListFilter(
            param="direction",
            label=_("Direction"),
            lookup="direction_id",
            choices=lambda user: Direction.all_objects.values_list("pk", "name"),
        ),
    )

    @cached_property
    def month(self):
        form = SheetMonthForm(self.request.GET)
        if form.is_valid():
            return form.cleaned_data["month"]
        return timezone.localdate().replace(day=1)

    @cached_property
    def selected_filters(self):
        selections = []
        for field in self.filters:
            options = field.options(self.request.user)
            value = self.request.GET.get(field.param, "")
            selections.append((field, options, value if value in dict(options) else ""))
        return selections

    @cached_property
    def sort(self):
        raw = self.request.GET.get("sort", "0")
        return raw if raw.removeprefix("-") in GROUP_SORTS else "0"

    @cached_property
    def report(self):
        groups = Group.objects.all()
        for field, options, value in self.selected_filters:
            groups = field.apply(groups, value, options)
        return attendance_report(self.month, groups)

    def query(self, **overrides):
        values = {
            "month": self.month.strftime("%Y-%m"),
            **{field.param: value for field, _options, value in self.selected_filters if value},
            "sort": self.sort,
        }
        return urlencode({**values, **overrides})

    def sorted_groups(self):
        key = attrgetter(GROUP_SORTS[self.sort.removeprefix("-")])
        rows = sorted(self.report.groups, key=lambda row: row.group.pk)
        known, unknown = [], []
        for row in rows:
            value = key(row)
            if value is None:
                unknown.append(row)
            else:
                sort_value = value if isinstance(value, (int, float)) else str(value).casefold()
                known.append((sort_value, row))
        known.sort(key=lambda item: item[0], reverse=self.sort.startswith("-"))
        return [row for value, row in known] + unknown

    def summary(self):
        report = self.report
        return (
            (_("Average attendance (%)"), report.marks.percent),
            (_("Total absences"), report.marks.missed),
            (_("Excused absences"), report.marks.excused),
            (_("Students who left"), report.left),
        )


class AttendanceReportView(ReadRequiredMixin, ScreenMixin, AttendanceReportSelection, TemplateView):
    read_roles = ATTENDANCE_REPORT_ROLES
    section_key = "attendance_report"
    list_url_name = "attendance:report"
    template_name = "attendance/report.html"

    def month_url(self, delta):
        month = shift_month(self.month, delta)
        return f"?{self.query(month=month.strftime('%Y-%m'))}" if month else None

    def group_headers(self):
        headers = []
        for index, column in enumerate(GROUP_COLUMNS):
            key = str(index)
            direction = {"-" + key: "descending", key: "ascending"}.get(self.sort, "")
            sort = "-" + key if direction == "ascending" else key
            headers.append(
                {"label": column.label, "url": f"?{self.query(sort=sort)}", "direction": direction}
            )
        return headers

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        report = self.report
        user = self.request.user
        group_columns = (
            replace(GROUP_COLUMNS[0], link=lambda row: sheet_url(row.group.pk, self.month)),
            *GROUP_COLUMNS[1:],
        )
        context.update(
            page_title=_("Attendance and departures"),
            month=self.month,
            prev_month_url=self.month_url(-1),
            next_month_url=self.month_url(1),
            filters=self.selected_filters,
            is_filtered=any(value for _field, _options, value in self.selected_filters),
            sort=self.sort,
            summary=self.summary(),
            group_rows=[render_row(row, group_columns, (), user) for row in self.sorted_groups()],
            group_headers=self.group_headers(),
            teacher_rows=[render_row(row, TEACHER_COLUMNS, (), user) for row in report.teachers],
            teacher_columns=TEACHER_COLUMNS,
            departure_rows=[
                render_row(row, DEPARTURE_COLUMNS, (), user) for row in report.departures
            ],
            departure_columns=DEPARTURE_COLUMNS,
            export_url=(
                f"{reverse('attendance:report_export')}?{self.query()}" if is_admin(user) else None
            ),
        )
        return context


class AttendanceReportExportView(ReadRequiredMixin, AttendanceReportSelection, View):
    read_roles = (Role.ADMIN,)

    def head(self, request):
        return HttpResponse(content_type=XLSX_TYPE)

    def get(self, request):
        month = self.month.strftime("%Y-%m")
        filters = {"month": month}
        display = [{"label": str(_("Month")), "value": month}]
        for field, options, value in self.selected_filters:
            if value:
                filters[field.param] = value
                display.append({"label": str(field.label), "value": str(dict(options)[value])})
        labels, values = zip(*self.summary(), strict=True)
        report = self.report
        sheets = [(_("Summary"), [_("Month"), *labels], [(month, *values)])]
        for title, columns, rows in (
            (_("By group"), GROUP_COLUMNS, self.sorted_groups()),
            (_("By teacher"), TEACHER_COLUMNS, report.teachers),
            (_("Departures"), DEPARTURE_COLUMNS, report.departures),
        ):
            sheets.append(
                (
                    title,
                    [column.label for column in columns],
                    # A list, not a generator: a generator would read ``columns``
                    # after the loop has moved on to the last sheet.
                    [[column.render(row) for column in columns] for row in rows],
                )
            )
        return export_workbook(
            request,
            sender=type(self),
            section="attendance.report",
            sheets=sheets,
            filters=filters,
            filter_display=display,
        )
