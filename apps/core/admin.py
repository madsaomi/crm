"""Admin base class for archivable models (superuser maintenance tool)."""

from __future__ import annotations

from django.contrib import admin, messages
from django.contrib.admin.utils import flatten_fieldsets
from django.core.exceptions import ValidationError
from django.db import router, transaction
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext
from simple_history.admin import SimpleHistoryAdmin

from apps.core.archiving import restore_record

from .versions import VERSION_FIELD, EditVersion, record_version, version_field


class ArchivedListFilter(admin.SimpleListFilter):
    title = _("archived")
    parameter_name = "archived"

    def lookups(self, request, model_admin):
        return [("no", _("No")), ("yes", _("Yes"))]

    def queryset(self, request, queryset):
        if self.value() == "yes":
            return queryset.archived()
        if self.value() == "no":
            return queryset.not_archived()
        return queryset


class AuditedModelAdmin(SimpleHistoryAdmin):
    """Shows archived rows too; "delete" archives, and archived rows can be restored.

    Every archive and restore goes through ``_archive_one`` / ``_restore_one``
    (the admin twins of the screens' ``archive_record`` / ``restore_record``);
    a model whose changes have rules of their own (groups: services under
    locks) overrides them and ``save_model``. A ``ValidationError`` raised
    while saving or deleting rolls the change back and is shown as an error
    message on the same page.
    """

    list_filter = (ArchivedListFilter,)
    actions = ("archive_selected", "restore_selected")

    def get_queryset(self, request: HttpRequest) -> QuerySet:
        queryset = self.model.all_objects.get_queryset()
        ordering = self.get_ordering(request)
        return queryset.order_by(*ordering) if ordering else queryset

    def get_actions(self, request: HttpRequest):
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)
        return actions

    def get_form(self, request, obj=None, **kwargs):
        if "fields" not in kwargs:
            kwargs["fields"] = flatten_fieldsets(self.get_fieldsets(request, obj))
        if isinstance(kwargs["fields"], (tuple, list)):
            kwargs["fields"] = [field for field in kwargs["fields"] if field != VERSION_FIELD]
        form_class = super().get_form(request, obj, **kwargs)
        if obj is None or not self.has_change_permission(request, obj):
            return form_class

        url_name = getattr(request.resolver_match, "url_name", "") or ""
        restoring_version = url_name.endswith("_simple_history")
        current = self.model.all_objects.filter(pk=obj.pk).first() if restoring_version else obj

        class VersionedAdminForm(form_class):
            record_version = version_field()

            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.initial[VERSION_FIELD] = record_version(current)

            def clean(self):
                data = super().clean()
                if self.instance.pk:
                    EditVersion.from_form(self).lock_and_check(
                        self.instance, allow_missing=restoring_version
                    )
                return data

        return VersionedAdminForm

    def history_form_view(self, request, *args, **kwargs):
        view = super().history_form_view
        if request.method == "POST":
            with transaction.atomic(using=router.db_for_write(self.model)):
                return view(request, *args, **kwargs)
        return view(request, *args, **kwargs)

    # --- per-row hooks ---------------------------------------------------

    def _archive_one(self, obj, by) -> bool:
        return obj.archive(by=by)

    def _restore_one(self, obj, by) -> bool:
        return restore_record(obj, by=by)

    # --- refusals become messages ----------------------------------------

    def changeform_view(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        return self._refusing(request, super().changeform_view, *args, **kwargs)

    def delete_view(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        return self._refusing(request, super().delete_view, *args, **kwargs)

    def _refusing(self, request: HttpRequest, view, *args, **kwargs) -> HttpResponse:
        # The admin runs the save / delete in a transaction, already rolled
        # back when the refusal reaches here.
        try:
            return view(request, *args, **kwargs)
        except ValidationError as error:
            self.message_user(request, " ".join(error.messages), messages.ERROR)
            return HttpResponseRedirect(request.get_full_path())

    def delete_model(self, request: HttpRequest, obj) -> None:
        self._archive_one(obj, request.user)

    def delete_queryset(self, request: HttpRequest, queryset: QuerySet) -> None:
        self._archive_rows(request, queryset)

    def _archive_rows(self, request: HttpRequest, queryset: QuerySet) -> int:
        """Archives row by row; a refused row stays as it was and is reported."""
        changed = 0
        for obj in queryset:
            try:
                changed += self._archive_one(obj, request.user)
            except ValidationError as error:
                self.message_user(
                    request,
                    _("“%(obj)s” cannot be archived: %(reason)s")
                    % {"obj": obj, "reason": " ".join(error.messages)},
                    messages.ERROR,
                )
        return changed

    @admin.action(description=_("Archive selected"))
    def archive_selected(self, request: HttpRequest, queryset: QuerySet) -> None:
        changed = self._archive_rows(request, queryset)
        self.message_user(
            request,
            ngettext("%d row archived.", "%d rows archived.", changed) % changed,
            messages.SUCCESS,
        )

    @admin.action(description=_("Restore selected"))
    def restore_selected(self, request: HttpRequest, queryset: QuerySet) -> None:
        """Restores row by row; a row that may not come back (``restore()``
        raises ``ValidationError``) stays archived and is reported."""
        changed = 0
        for obj in queryset:
            try:
                changed += self._restore_one(obj, request.user)
            except ValidationError as error:
                self.message_user(
                    request,
                    _("“%(obj)s” cannot be restored: %(reason)s")
                    % {"obj": obj, "reason": " ".join(error.messages)},
                    messages.ERROR,
                )
        self.message_user(
            request,
            ngettext("%d row restored.", "%d rows restored.", changed) % changed,
            messages.SUCCESS,
        )


class ReadOnlyAuditedAdmin(AuditedModelAdmin):
    """Records that change only through services (enrollments, lessons,
    attendance): the admin shows them and their history, nothing more."""

    actions = ()

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj=None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj=None) -> bool:
        return False
