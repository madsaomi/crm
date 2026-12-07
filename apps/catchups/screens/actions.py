"""Result marking, archiving and restoring of catch-ups."""

from __future__ import annotations

from functools import cached_property

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext as _
from django.views import View

from apps.core.versions import VERSION_FIELD, EditVersion
from apps.ui.views import RestoreRequiredMixin, WriteRequiredMixin

from .. import links, services
from ..models import CatchUp, CatchUpStatus
from .base import CatchUpSection, _back, _go_back


class MarkResultView(CatchUpSection, WriteRequiredMixin, View):
    """POST: record the result of a planned catch-up (done / no-show)."""

    http_method_names = ["post"]
    status: str

    @cached_property
    def catchup(self) -> CatchUp:
        return get_object_or_404(CatchUp.all_objects.all(), pk=self.kwargs["pk"])

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        try:
            services.mark_catchup(
                self.catchup,
                status=self.status,
                by=request.user,
                version=EditVersion(request.POST.get(VERSION_FIELD, "")),
            )
        except ValidationError as error:
            for message in error.messages:
                messages.error(request, message)
        else:
            messages.success(request, self.success_message())
        return _go_back(request, _back(request, links.list_url()))

    def success_message(self) -> str:
        raise NotImplementedError


class MarkDoneView(MarkResultView):
    status = CatchUpStatus.DONE

    def success_message(self) -> str:
        return _("Catch-up marked as done.")


class MarkNoShowView(MarkResultView):
    status = CatchUpStatus.NO_SHOW

    def success_message(self) -> str:
        return _("Catch-up marked as not attended.")


class CatchUpArchiveView(CatchUpSection, WriteRequiredMixin, View):
    """Archive a catch-up entered by mistake (no reason: «Cancel» is the one
    with a reason)."""

    http_method_names = ["post"]

    @cached_property
    def catchup(self) -> CatchUp:
        return get_object_or_404(CatchUp.all_objects.all(), pk=self.kwargs["pk"])

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        if services.archive_catchup(self.catchup, by=request.user):
            messages.success(request, _("Catch-up moved to the archive."))
        return _go_back(request, _back(request, links.list_url()))


class CatchUpRestoreView(CatchUpSection, RestoreRequiredMixin, View):
    """Bring an archived catch-up back (administrators, SPEC §6.1)."""

    http_method_names = ["post"]

    @cached_property
    def catchup(self) -> CatchUp:
        return get_object_or_404(CatchUp.all_objects.all(), pk=self.kwargs["pk"])

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        try:
            restored = services.restore_catchup(self.catchup, by=request.user)
        except ValidationError as error:
            for message in error.messages:
                messages.error(request, message)
        else:
            if restored:
                messages.success(request, _("Catch-up restored."))
        return _go_back(request, _back(request, links.list_url()))
