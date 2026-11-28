"""Admin base class for archivable models (superuser maintenance tool)."""

from __future__ import annotations

from django.contrib import admin, messages
from django.db.models import QuerySet
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext
from simple_history.admin import SimpleHistoryAdmin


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
    """Shows archived rows too; "delete" archives, and archived rows can be restored."""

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

    def delete_model(self, request: HttpRequest, obj) -> None:
        obj.archive(by=request.user)

    def delete_queryset(self, request: HttpRequest, queryset: QuerySet) -> None:
        for obj in queryset:
            obj.archive(by=request.user)

    @admin.action(description=_("Archive selected"))
    def archive_selected(self, request: HttpRequest, queryset: QuerySet) -> None:
        changed = sum(obj.archive(by=request.user) for obj in queryset)
        self.message_user(
            request,
            ngettext("%d row archived.", "%d rows archived.", changed) % changed,
            messages.SUCCESS,
        )

    @admin.action(description=_("Restore selected"))
    def restore_selected(self, request: HttpRequest, queryset: QuerySet) -> None:
        changed = sum(obj.restore(by=request.user) for obj in queryset)
        self.message_user(
            request,
            ngettext("%d row restored.", "%d rows restored.", changed) % changed,
            messages.SUCCESS,
        )
