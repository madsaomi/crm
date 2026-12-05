"""Contract screens: drawing up, editing, cancelling, restoring and serving
the scan. Every screen shares ``ContractsSection``: only administrators and
managers open them (``accounts.roles.CONTRACT_ROLES``); a teacher or a
supporter gets a 403 on every one, an anonymous visitor the sign-in page.
Restoring a cancelled contract is for administrators (the shared
``RestoreView``). Changes go through ``services``.

The scan is served by ``ContractScanView`` only, with the same role check; it
is never linked through ``MEDIA_URL``. The form of a contract is the shared
``ui/form.html``, which turns on multipart encoding for a form with a file.
"""

from __future__ import annotations

import os
from functools import cached_property
from typing import Any

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import FileResponse, Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic import FormView

from apps.core.versions import EditVersion
from apps.students.models import Student
from apps.ui.forms import ArchiveForm, add_validation_error
from apps.ui.versions import VersionedFormMixin
from apps.ui.views import (
    ArchivableDetailView,
    ReadRequiredMixin,
    RestoreView,
    ScreenMixin,
    SectionAccessMixin,
    WriteRequiredMixin,
    safe_next_url,
)

from . import services
from .forms import ContractForm
from .models import Contract, ContractStatus
from .policy import CONTRACT_ROLES, RESTORE_ROLES


class ContractsSection(SectionAccessMixin, ScreenMixin):
    """Shared by every contract screen: administrators and managers only."""

    model = Contract
    section_key = "students"
    list_url_name = "students:student_list"
    read_roles = CONTRACT_ROLES
    write_roles = CONTRACT_ROLES
    restore_roles = RESTORE_ROLES
    url_prefix = "contracts:contract"


class ContractDetailView(ContractsSection, ArchivableDetailView):
    template_name = "contracts/detail.html"
    audit_views = True  # ASSUMPTION(Q-24)

    def get_queryset(self):
        return super().get_queryset().select_related("student")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if self.live_target():
            return context
        # Cancellation is a separate form with a reason and a record version.
        context["cancel_contract_url"] = context.pop("archive_url")
        if context["edit_url"]:
            context["edit_url"] = reverse(
                self.url_name("update"),
                args=[self.object.pk],
                query={"next": self.object.get_absolute_url()},
            )
        if self.object.scan:
            context["scan_url"] = reverse("contracts:contract_scan", args=[self.object.pk])
        return context


def _back(request: HttpRequest, fallback: str) -> str:
    """The posted or linked ``next`` when it is a page of this site, else ``fallback``."""
    return safe_next_url(request, request.POST.get("next") or request.GET.get("next")) or fallback


class ContractFormView(ContractsSection, WriteRequiredMixin, FormView):
    """A contract form: back to ``?next=`` (the student card) or the given page."""

    template_name = "contracts/form.html"

    def fallback_url(self) -> str:
        raise NotImplementedError

    def get_success_url(self) -> str:
        return _back(self.request, self.fallback_url())

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["cancel_url"] = self.get_success_url()
        context.setdefault("intro", [])
        return context


class ContractCreateView(ContractFormView):
    """Draw up a contract for one of the student's numbers (the link carries it)."""

    form_class = ContractForm

    @cached_property
    def student(self) -> Student:
        return get_object_or_404(Student.all_objects.all(), pk=self.kwargs["student_pk"])

    def get_initial(self) -> dict[str, Any]:
        return {
            "number": self.request.GET.get("number", "").strip().upper(),
            "status": ContractStatus.FORMED,
        }

    def fallback_url(self) -> str:
        return self.student.get_absolute_url()

    def form_valid(self, form: ContractForm) -> HttpResponse:
        data = form.cleaned_data
        try:
            services.create_contract(
                self.student,
                number=data["number"],
                status=data["status"],
                signed_on=data["signed_on"],
                terminated_on=data["terminated_on"],
                comment=data["comment"],
                scan=data["scan"],
                by=self.request.user,
            )
        except ValidationError as error:
            add_validation_error(form, error)
            return self.form_invalid(form)
        messages.success(self.request, _("Contract saved."))
        return HttpResponseRedirect(self.get_success_url())

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context.update(
            page_title=_("Draw up a contract: %(student)s") % {"student": self.student},
            intro=[str(self.student)],
        )
        return context


class ContractUpdateView(VersionedFormMixin, ContractFormView):
    """Edit a live contract; its number stays as it is."""

    form_class = ContractForm

    @cached_property
    def contract(self) -> Contract:
        contracts = Contract.all_objects if self.request.method == "POST" else Contract.objects
        return get_object_or_404(contracts.select_related("student"), pk=self.kwargs["pk"])

    def get_form_kwargs(self) -> dict[str, Any]:
        return {**super().get_form_kwargs(), "instance": self.contract}

    def get_edit_record(self, form):
        return self.contract

    def fallback_url(self) -> str:
        return self.contract.student.get_absolute_url()

    def form_valid(self, form: ContractForm) -> HttpResponse:
        data = form.cleaned_data
        try:
            services.update_contract(
                self.contract,
                terms=services.ContractTerms(
                    status=data["status"],
                    signed_on=data["signed_on"],
                    terminated_on=data["terminated_on"],
                    comment=data["comment"],
                    scan=data["scan"],
                ),
                by=self.request.user,
                version=EditVersion.from_form(form),
            )
        except ValidationError as error:
            add_validation_error(form, error)
            return self.form_invalid(form)
        messages.success(self.request, _("Contract saved."))
        return HttpResponseRedirect(self.get_success_url())

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        contract = self.contract
        context.update(
            page_title=_("Edit contract: %(contract)s") % {"contract": contract},
            intro=[str(contract.student)],
        )
        return context


class ContractArchiveView(VersionedFormMixin, ContractFormView):
    """Cancel a contract made by mistake, with a reason."""

    form_class = ArchiveForm

    @cached_property
    def contract(self) -> Contract:
        contracts = Contract.all_objects if self.request.method == "POST" else Contract.objects
        return get_object_or_404(contracts.select_related("student"), pk=self.kwargs["pk"])

    def get_edit_record(self, form):
        return self.contract

    def fallback_url(self) -> str:
        return self.contract.student.get_absolute_url()

    def form_valid(self, form: ArchiveForm) -> HttpResponse:
        try:
            services.archive_contract(
                self.contract,
                reason=form.cleaned_data["archive_reason"],
                by=self.request.user,
                version=EditVersion.from_form(form),
            )
        except ValidationError as error:
            add_validation_error(form, error)
            return self.form_invalid(form)
        messages.success(self.request, _("Contract cancelled."))
        return HttpResponseRedirect(self.get_success_url())

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        contract = self.contract
        context.update(
            page_title=_("Cancel contract %(number)s") % {"number": contract.number},
            intro=[
                str(contract.student),
                _("Contract %(number)s is now «%(status)s».")
                % {"number": contract.number, "status": contract.get_status_display()},
            ],
            submit_label=_("Cancel the contract"),
            submit_style="btn-danger",
            cancel_label=_("Back"),
        )
        return context


class ContractRestoreView(ContractsSection, RestoreView):
    """The shared ``RestoreView`` (administrators) through ``services.restore_contract``,
    which locks in order and clears the reason; back to the card (``next``)."""

    model = Contract

    def restore_record(self, contract: Contract) -> bool:
        return services.restore_contract(contract, by=self.request.user)


class ContractScanView(ContractsSection, ReadRequiredMixin, View):
    """The scan of a contract, for administrators and managers only.

    The file is found by the contract's pk, never by a path from the request;
    a contract without a scan is a 404, and no path outside the stored file
    can be reached.
    """

    http_method_names = ["get"]

    def get(self, request: HttpRequest, pk: int) -> HttpResponse:
        contract = get_object_or_404(Contract.all_objects, pk=pk)
        if not contract.scan:
            raise Http404("No scan")
        try:
            scan = contract.scan.open("rb")
        except FileNotFoundError:
            raise Http404("No scan file") from None
        response = FileResponse(
            scan, as_attachment=True, filename=os.path.basename(contract.scan.name)
        )
        # A private document: downloaded, never shown inline, never cached,
        # never sniffed into another type.
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response
