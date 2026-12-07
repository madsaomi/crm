"""POST row actions: archive and restore."""

from __future__ import annotations

from typing import Any

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic.detail import SingleObjectMixin

from apps.core.archiving import restore_record

from .access import RestoreRequiredMixin, ScopedObjectMixin, WriteRequiredMixin
from .screen import ScreenMixin, redirect_back, safe_next_url


class RowActionView(ScopedObjectMixin, WriteRequiredMixin, ScreenMixin, SingleObjectMixin, View):
    """POST-only action on one row (looked up inside the section's scope), then
    back where it was started.

    That is the list (its query string kept), or the page named by a posted
    ``next`` when it is a URL of this site (a record card posts its own).
    """

    http_method_names = ["post"]

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        self.object = self.get_object()
        self.perform(self.object)
        next_url = self.get_next_url()
        if next_url:
            return redirect_back(request, next_url, keep_query=False)
        return redirect_back(request, self.get_list_url())

    def get_next_url(self) -> str | None:
        """The posted ``next`` if it stays on this site, else ``None``."""
        return safe_next_url(self.request, self.request.POST.get("next"))

    def perform(self, obj) -> None:
        raise NotImplementedError


class ArchiveView(RowActionView):
    """Moves a row to the archive. A section whose archiving has rules of its
    own (a group with students) overrides ``archive_record``; a
    ``ValidationError`` from it is shown as an error and nothing changes."""

    def get_queryset(self) -> QuerySet:
        return self.model.all_objects.all()

    def archive_record(self, obj) -> bool:
        return obj.archive(by=self.request.user)

    def perform(self, obj) -> None:
        try:
            archived = self.archive_record(obj)
        except ValidationError as error:
            messages.error(
                self.request,
                _("“%(obj)s” cannot be archived: %(reason)s")
                % {"obj": obj, "reason": " ".join(error.messages)},
            )
            return
        if archived:
            messages.success(self.request, _("“%(obj)s” moved to the archive.") % {"obj": obj})


class RestoreView(RestoreRequiredMixin, RowActionView):
    """Brings an archived row back; open to ``restore_roles``, not ``write_roles``.

    A section that must check more under a lock overrides ``restore_record``."""

    def get_queryset(self) -> QuerySet:
        return self.model.all_objects.all()

    def restore_record(self, obj) -> bool:
        return restore_record(obj, by=self.request.user)

    def perform(self, obj) -> None:
        try:
            restored = self.restore_record(obj)
        except ValidationError as error:
            messages.error(
                self.request,
                _("“%(obj)s” cannot be restored: %(reason)s")
                % {"obj": obj, "reason": " ".join(error.messages)},
            )
            return
        if restored:
            messages.success(self.request, _("“%(obj)s” restored.") % {"obj": obj})
