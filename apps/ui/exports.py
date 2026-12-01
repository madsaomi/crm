from io import BytesIO

from django.core.exceptions import PermissionDenied
from django.http import FileResponse
from django.urls import reverse
from django.utils.encoding import force_str
from django.utils.formats import localize
from django.utils.translation import gettext as _
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

from apps.accounts.roles import is_admin

from .signals import list_exported

XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _cell(value):
    if value is None or isinstance(value, (int, float, bool)):
        return value
    text = ILLEGAL_CHARACTERS_RE.sub("�", force_str(localize(value)))
    return f"'{text}" if text.startswith(("=", "+", "-", "@")) else text


class ExcelExportMixin:
    """Export the list's own filtered queryset and columns, before pagination."""

    export_url_name = ""
    export_section = ""
    export_xlsx = False

    def get(self, request, *args, **kwargs):
        if not self.export_xlsx:
            return super().get(request, *args, **kwargs)
        if not is_admin(request.user):
            raise PermissionDenied
        if request.method == "HEAD":
            return FileResponse(content_type=XLSX_TYPE)

        columns = self.get_columns()
        workbook = Workbook(write_only=True)
        sheet = workbook.create_sheet()
        sheet.append([_cell(column.label) for column in columns])
        row_count = 0
        for record in self.get_queryset().iterator(chunk_size=1000):
            sheet.append([_cell(column.render(record)) for column in columns])
            row_count += 1
        data = BytesIO()
        workbook.save(data)
        data.seek(0)

        section = self.export_section or self.model._meta.label_lower
        filters, filter_display = self.get_export_filters()
        list_exported.send(
            sender=type(self),
            request=request,
            section=section,
            filters=filters,
            filter_display=filter_display,
            row_count=row_count,
        )
        response = FileResponse(
            data,
            as_attachment=True,
            filename=f"{section.split('.')[-1]}.xlsx",
            content_type=XLSX_TYPE,
        )
        response["Cache-Control"] = "private, no-store"
        return response

    def get_export_filters(self) -> tuple[dict[str, str], list[dict[str, str]]]:
        values, display = {}, []
        if self.is_searchable() and (term := self.get_search_term()):
            values["q"] = term
            display.append({"label": _("Search"), "value": term})
        for list_filter in self.filters:
            raw = self.request.GET.get(list_filter.param)
            choices = dict(self.filter_options[list_filter.param])
            if raw and raw in choices:
                values[list_filter.param] = raw
                display.append({"label": str(list_filter.label), "value": str(choices[raw])})
        if getattr(self, "show_archived", lambda: False)():
            values["archived"] = "1"
            display.append({"label": _("Show archive"), "value": _("Yes")})
        return values, display

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if is_admin(self.request.user):
            query = context["querystring"]
            url = reverse(self.export_url_name)
            context["export_url"] = f"{url}?{query}" if query else url
        return context
