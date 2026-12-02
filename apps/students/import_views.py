"""Screens of the student import (task 31): upload, preview with column
mapping, import. Administrators only: it creates many records at once."""

from __future__ import annotations

from django import forms
from django.contrib import messages
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_http_methods

from apps.accounts.access import role_required
from apps.accounts.roles import Role
from apps.ui.forms import StyledFormMixin

from . import importing
from .models import StudentImport

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
PREVIEW_ROWS = 300
SAMPLE_VALUES = 3


class UploadForm(StyledFormMixin, forms.Form):
    file = forms.FileField(
        label=gettext_lazy("Excel file (.xlsx)"),
        help_text=gettext_lazy(
            "The first sheet is read; its first row holds the column names. "
            "Nothing is saved before you check the preview."
        ),
        widget=forms.FileInput(attrs={"accept": ".xlsx"}),
    )

    def clean_file(self):
        upload = self.cleaned_data["file"]
        if not upload.name.lower().endswith(".xlsx"):
            raise forms.ValidationError(_("Choose an .xlsx file (Excel or Google Sheets export)."))
        if upload.size > MAX_UPLOAD_BYTES:
            raise forms.ValidationError(_("The file is larger than 5 MB."))
        try:
            self.sheet = importing.read_workbook(upload)
        except importing.ImportFileError as error:
            raise forms.ValidationError(str(error)) from error
        return upload


def _section_context(title):
    list_url = reverse("students:student_list")
    return {
        "page_title": title,
        "section_key": "students",
        "nav_key": "",
        "list_url": list_url,
        "cancel_url": list_url,
    }


@role_required(Role.ADMIN)
@require_http_methods(["GET", "POST"])
def upload(request):
    form = UploadForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        header, rows = form.sheet
        batch = StudentImport.objects.create(
            created_by=request.user,
            file_name=form.cleaned_data["file"].name[:255],
            header=header,
            rows=rows,
            mapping=importing.guess_mapping(header),
        )
        return HttpResponseRedirect(batch.get_absolute_url())
    return render(
        request,
        "students/import_upload.html",
        {
            **_section_context(_("Import students from Excel")),
            "form": form,
            "submit_label": _("Upload and preview"),
            "recent": StudentImport.objects.filter(imported_at__isnull=False)[:5],
        },
    )


def _columns(batch):
    return [
        {
            "index": index,
            "title": title or _("Column %(number)d") % {"number": index + 1},
            "key": batch.mapping[index] if index < len(batch.mapping) else "",
            "samples": [row[index] for row in batch.rows if row[index]][:SAMPLE_VALUES],
        }
        for index, title in enumerate(batch.header)
    ]


@role_required(Role.ADMIN)
@require_http_methods(["GET", "POST"])
def preview(request, pk):
    batch = get_object_or_404(StudentImport, pk=pk)
    list_url = reverse("students:student_list")
    if batch.imported_at is not None:
        if request.method == "POST":
            messages.info(request, _("This file has already been imported."))
            return HttpResponseRedirect(list_url)
        raise Http404
    if request.method == "POST":
        if request.POST.get("action") == "import":
            try:
                batch = importing.run_import(batch.pk, by=request.user)
            except importing.AlreadyImportedError:
                messages.info(request, _("This file has already been imported."))
            else:
                messages.success(
                    request,
                    _("Students imported: %(imported)d, skipped: %(skipped)d.")
                    % {"imported": batch.imported_count, "skipped": batch.skipped_count},
                )
            return HttpResponseRedirect(list_url)
        width = len(batch.header)
        batch.mapping = importing.clean_mapping(
            (request.POST.get(f"column-{index}", "") for index in range(width)), width
        )
        batch.save(update_fields=["mapping"])
        return HttpResponseRedirect(batch.get_absolute_url())

    planned = importing.plan_rows(batch.rows, batch.mapping)
    counts = {
        status: sum(row.status == status for row in planned)
        for status in (importing.NEW, importing.DUPLICATE, importing.ERROR)
    }
    # Problems first, so they are seen without scrolling through a long sheet.
    order = {importing.ERROR: 0, importing.DUPLICATE: 1, importing.NEW: 2}
    shown = sorted(planned, key=lambda row: (order[row.status], bool(not row.warnings)))
    mapped = set(batch.mapping)
    return render(
        request,
        "students/import_preview.html",
        {
            **_section_context(_("Import preview: %(file)s") % {"file": batch.file_name}),
            "batch": batch,
            "columns": _columns(batch),
            "fields": importing.FIELDS,
            "rows": shown[:PREVIEW_ROWS],
            "hidden_rows": max(len(shown) - PREVIEW_ROWS, 0),
            "counts": counts,
            "names_mapped": "full_name" in mapped or {"last_name", "first_name"} <= mapped,
            "statuses": {
                "new": importing.NEW,
                "duplicate": importing.DUPLICATE,
                "error": importing.ERROR,
            },
        },
    )
