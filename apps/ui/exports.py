from io import BytesIO

from django.core.exceptions import PermissionDenied
from django.http import FileResponse, HttpResponseBadRequest
from django.urls import reverse
from django.utils.encoding import force_str
from django.utils.formats import localize
from django.utils.translation import gettext as _
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

from apps.accounts.roles import is_admin

from .bulk import parse_selected_ids
from .listing import BulkAction, list_column_addons_for
from .signals import list_exported

XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_SELECTED_ROWS = 1000


def _cell(value):
    if value is None or isinstance(value, (int, float, bool)):
        return value
    text = ILLEGAL_CHARACTERS_RE.sub("�", force_str(localize(value)))
    return f"'{text}" if text.startswith(("=", "+", "-", "@")) else text


def export_workbook(request, *, sender, section, sheets, filters, filter_display):
    """Write and audit an Excel download. Each sheet supplies a title, headers and rows."""
    if not is_admin(request.user):
        raise PermissionDenied
    if request.method == "HEAD":
        return FileResponse(content_type=XLSX_TYPE)

    workbook = Workbook(write_only=True)
    row_count = 0
    for title, headers, rows in sheets:
        sheet = workbook.create_sheet(title=force_str(title) if title is not None else None)
        sheet.append([_cell(label) for label in headers])
        for values in rows:
            sheet.append([_cell(value) for value in values])
            row_count += 1
    data = BytesIO()
    workbook.save(data)
    data.seek(0)

    list_exported.send(
        sender=sender,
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


class ExcelExportMixin:
    """Export the list's own filtered queryset and columns, before pagination."""

    export_url_name = ""
    export_section = ""
    export_xlsx = False

    def get(self, request, *args, **kwargs):
        if not self.export_xlsx:
            return super().get(request, *args, **kwargs)
        return self.export_response(request, request.GET.get("ids"))

    def post(self, request, *args, **kwargs):
        if not self.export_xlsx:
            return super().post(request, *args, **kwargs)
        return self.export_response(request, request.POST.get("ids", ""))

    def export_response(self, request, raw_ids):
        if not is_admin(request.user):
            raise PermissionDenied
        if request.method == "HEAD":
            return FileResponse(content_type=XLSX_TYPE)
        selected_ids = None
        if raw_ids is not None:
            selected_ids = parse_selected_ids(raw_ids, limit=MAX_SELECTED_ROWS)
            if selected_ids is None:
                return HttpResponseBadRequest()

        queryset = self.get_queryset()
        if selected_ids is not None:
            queryset = queryset.filter(pk__in=selected_ids)
        columns = self.get_columns()
        headers = [column.label for column in columns]
        has_prepare = hasattr(self, "prepare_list_objects") and any(
            addon.prepare is not None for addon in list_column_addons_for(self.get_list_url_name())
        )
        if has_prepare:
            records = list(queryset)
            self.prepare_list_objects(records)
            row_iter = enumerate(records, start=1)
        else:
            row_iter = enumerate(queryset.iterator(chunk_size=1000), start=1)
        rows = (
            [column.render(record, row_number=index) for column in columns]
            for index, record in row_iter
        )
        filters, filter_display = self.get_export_filters()
        return export_workbook(
            request,
            sender=type(self),
            section=self.export_section or self.model._meta.label_lower,
            sheets=[(None, headers, rows)],
            filters=filters,
            filter_display=filter_display,
        )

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

    def get_export_url(self):
        if not is_admin(self.request.user):
            return None
        query = self.request.GET.copy()
        query.pop("page", None)
        query.pop("ids", None)
        url = reverse(self.export_url_name)
        return f"{url}?{query.urlencode()}" if query else url

    def get_bulk_actions(self):
        actions = super().get_bulk_actions()
        if url := self.get_export_url():
            return (BulkAction(label=_("Export selected to Excel"), url=url), *actions)
        return actions

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["export_url"] = self.get_export_url()
        return context
