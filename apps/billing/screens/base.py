"""Shared pieces of the money screens: the section, its helpers and base views."""

from __future__ import annotations

from functools import cached_property
from typing import Any

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404
from django.views.generic import FormView

from apps.groups.models import Enrollment, Group
from apps.groups.policy import visible_groups
from apps.students.models import Student
from apps.ui.views import (
    ScreenMixin,
    SectionAccessMixin,
    WriteRequiredMixin,
    redirect_back,
    safe_next_url,
)

from ..policy import MONEY_ROLES, RESTORE_ROLES


class BillingSection(SectionAccessMixin, ScreenMixin):
    """Shared by every money screen: administrators and managers only."""

    model = Student
    section_key = "billing"
    list_url_name = "billing:debtor_list"
    read_roles = MONEY_ROLES
    write_roles = MONEY_ROLES
    restore_roles = RESTORE_ROLES


def _first_error(form) -> str:
    return next(iter(form.errors.values()))[0]


def _back(request: HttpRequest, fallback: str) -> str:
    """The posted or linked ``next`` when it is a page of this site, else ``fallback``."""
    return safe_next_url(request, request.POST.get("next") or request.GET.get("next")) or fallback


def _go_back(request: HttpRequest, fallback: str) -> HttpResponse:
    """Back to ``next`` (or ``fallback``); ``HX-Redirect`` for HTMX (a row action's ``hx-post``)."""
    return redirect_back(request, _back(request, fallback), keep_query=False)


def _bad_input(message: str) -> HttpResponse:
    """A malformed request: 400, and HTMX leaves the page as it is."""
    response = HttpResponseBadRequest(message)
    response["HX-Reswap"] = "none"
    return response


def _report_refusal(request: HttpRequest, error: ValidationError) -> None:
    for message in error.messages:
        messages.error(request, message)


def _visible_groups(user) -> QuerySet:
    return visible_groups(Group.all_objects.all(), user)


class GroupScreen(BillingSection):
    # The header marks «Groups» on a group's money pages, as on its attendance sheet.
    section_key = "groups"
    request: HttpRequest
    kwargs: dict[str, Any]

    def scoped_group(self, pk: int) -> Group:
        groups = Group.all_objects.select_related("teacher", "level")
        return get_object_or_404(visible_groups(groups, self.request.user), pk=pk)


class EnrollmentScreen(BillingSection):
    request: HttpRequest
    kwargs: dict[str, Any]

    @cached_property
    def enrollment(self) -> Enrollment:
        enrollments = Enrollment.objects.filter(
            group__in=_visible_groups(self.request.user)
        ).select_related("student", "group__teacher", "group__level")
        return get_object_or_404(enrollments, pk=self.kwargs["pk"])


class BillingFormView(BillingSection, WriteRequiredMixin, FormView):
    """A money form: back to ``?next=`` (a card) or the given page after saving."""

    template_name = "billing/form.html"

    def load(self) -> object:
        """The record the form is about (404 before the form is shown)."""
        raise NotImplementedError

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        self.load()
        return super().get(request, *args, **kwargs)

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        self.load()
        return super().post(request, *args, **kwargs)

    def fallback_url(self) -> str:
        raise NotImplementedError

    def get_success_url(self) -> str:
        return _back(self.request, self.fallback_url())

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["cancel_url"] = self.get_success_url()
        context.setdefault("intro", [])
        return context
