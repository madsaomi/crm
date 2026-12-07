"""The record card with its history and registered regions."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from django.db.models import Model, QuerySet
from django.http import HttpRequest, HttpResponse
from django.urls import reverse
from django.views.generic import DetailView

from apps.realtime.topics import topic_for

from ..card_regions import RenderedRegion, card_regions_for
from ..history import HistoryEntry, Withheld, field_names, history_entries
from ..signals import record_viewed
from .access import ReadRequiredMixin, ScopedObjectMixin
from .screen import ScreenMixin


class ArchivableDetailView(ScopedObjectMixin, ReadRequiredMixin, ScreenMixin, DetailView):
    """The card of one archivable record: details, then its change history.

    Archived records open too (muted badge, "Restore" instead of "Edit" /
    "Archive"), so "Show archive" on the list never leads to a 404. Write
    buttons appear only for ``write_roles``, "Restore" only for
    ``restore_roles``; a record outside ``scope_queryset`` is a 404. Subclasses fill the
    ``card_main`` / ``card_aside`` blocks of ``ui/detail.html`` and add child
    rows whose changes belong on the card with ``get_history_records``.
    Archive / Restore pressed on the card come back to it (``next``).
    Regions other apps register for the model (``apps.ui.card_regions``)
    follow the main column, and their records join the history.
    """

    template_name = "ui/detail.html"
    show_record_presence = False
    show_live_regions = True
    audit_views = False

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        response = super().get(request, *args, **kwargs)
        if self.audit_views and request.method == "GET" and not self.live_target():
            record_viewed.send(sender=type(self), request=request, record=self.object)
        return response

    def get_queryset(self) -> QuerySet:
        return self.model.all_objects.all()

    def get_history_records(self) -> Iterable[Model]:
        return (self.object,)

    def get_history_withheld_fields(self) -> Withheld:
        """Fields whose changes this user may not see, per model (default: none)."""
        return {}

    def get_card_history(self, regions: list[RenderedRegion]) -> list[HistoryEntry]:
        region_records = [record for region in regions for record in region.content.history_records]
        withheld = _merge_withheld(
            self.get_history_withheld_fields(),
            *(region.content.withheld_fields for region in regions),
        )
        return history_entries(*self.get_history_records(), *region_records, withheld=withheld)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        obj = self.object
        if self.show_record_presence:
            context["realtime_topic"] = topic_for(obj)
        user = self.request.user
        can_write = self.can_write(user)
        live_target = self.live_target()
        regions = card_regions_for(obj, user, fragment_id=live_target)
        if live_target:
            context["card_regions"] = regions
            return context
        context.update(
            card_regions=regions,
            page_title=str(obj),
            breadcrumbs=[self.list_crumb()],
            is_archived=obj.is_archived,
            edit_url=self._url("update", can_write and not obj.is_archived),
            archive_url=self._url("archive", can_write and not obj.is_archived),
            restore_url=self._url("restore", obj.is_archived and self.can_restore(user)),
            history=self.get_card_history(regions),
        )
        return context

    def _url(self, screen: str, allowed: bool) -> str | None:
        return reverse(self.url_name(screen), args=[self.object.pk]) if allowed else None


def _merge_withheld(*parts: Withheld) -> dict[type[Model], frozenset[str]]:
    """Union of withheld fields per model: hidden by one part means hidden."""
    merged: dict[type[Model], frozenset[str]] = {}
    for part in parts:
        for model, fields in part.items():
            merged[model] = merged.get(model, frozenset()) | field_names(fields)
    return merged
