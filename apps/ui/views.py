"""Generic CRM screens: filtered lists, forms and POST row actions.

Access: any staff role may read; only ``write_roles`` (administrators by
default) may write. A section declares both once on its section mixin and
every list, form and action view of the section inherits them, so the list
never shows buttons the target views would refuse.
"""

from __future__ import annotations

from functools import cached_property
from typing import Any

from django.contrib import messages
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db.models import Q, QuerySet
from django.forms import BaseModelForm
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views import View
from django.views.generic import CreateView, ListView, UpdateView
from django.views.generic.detail import SingleObjectMixin

from apps.accounts.access import RoleRequiredMixin
from apps.accounts.roles import Role, can_act_as

from .listing import Column, ListFilter, Option, RowAction

ANY_STAFF_ROLE: tuple[Role, ...] = tuple(Role)


class WriteAccessMixin:
    """Who may change data on a screen. Read by lists (to show buttons) and write views."""

    write_roles: tuple[Role, ...] = (Role.ADMIN,)

    def can_write(self, user) -> bool:
        return can_act_as(user, *self.write_roles)


class StaffReadMixin(WriteAccessMixin, RoleRequiredMixin):
    allowed_roles = ANY_STAFF_ROLE


class WriteRequiredMixin(WriteAccessMixin, RoleRequiredMixin):
    @property
    def allowed_roles(self) -> tuple[Role, ...]:  # type: ignore[override]
        return self.write_roles


class ScreenMixin:
    """What every screen of a section shares: sidebar and the section's list URL.

    Each section defines one subclass (e.g. ``StaffSection``) that all its
    views inherit.
    """

    nav_template: str | None = None
    nav_key: str = ""
    list_url_name: str = ""

    def get_list_url_name(self) -> str:
        if not self.list_url_name:
            raise ImproperlyConfigured(f"{type(self).__name__} must set list_url_name.")
        return self.list_url_name

    def get_list_url(self) -> str:
        return reverse(self.get_list_url_name())

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context.update(
            nav_template=self.nav_template, nav_key=self.nav_key, list_url=self.get_list_url()
        )
        return context


def redirect_back(request: HttpRequest, url: str) -> HttpResponse:
    """Redirect to ``url`` keeping the current query string; HTMX-aware."""
    if request.GET:
        url = f"{url}?{request.GET.urlencode()}"
    if request.headers.get("HX-Request") == "true":
        response = HttpResponse()
        response["HX-Redirect"] = url
        return response
    return HttpResponseRedirect(url)


# --- lists ---------------------------------------------------------------


class FilteredListView(StaffReadMixin, ScreenMixin, ListView):
    template_name = "ui/list.html"
    paginate_by = 25
    columns: tuple[Column, ...] = ()
    search_fields: tuple[str, ...] = ()
    filters: tuple[ListFilter, ...] = ()
    create_url_name: str | None = None
    empty_text: str = gettext_lazy("Nothing here yet.")
    select_related: tuple[str, ...] = ()
    prefetch_related: tuple[str, ...] = ()

    def get_create_url_name(self) -> str | None:
        return self.create_url_name

    def get_row_actions(self) -> tuple[RowAction, ...]:
        return ()

    def get_base_queryset(self) -> QuerySet:
        return self.model._default_manager.all()

    def get_search_term(self) -> str:
        return self.request.GET.get("q", "").strip()

    @cached_property
    def filter_options(self) -> dict[str, list[Option]]:
        """Each filter's options, computed once per request (queryset + template)."""
        return {f.param: f.options() for f in self.filters}

    def get_queryset(self) -> QuerySet:
        queryset = self.get_base_queryset()
        if self.select_related:
            queryset = queryset.select_related(*self.select_related)
        if self.prefetch_related:
            queryset = queryset.prefetch_related(*self.prefetch_related)
        term = self.get_search_term()
        if term and self.search_fields:
            condition = Q()
            for field_name in self.search_fields:
                condition |= Q(**{f"{field_name}__icontains": term})
            queryset = queryset.filter(condition)
        for list_filter in self.filters:
            queryset = list_filter.apply(
                queryset,
                self.request.GET.get(list_filter.param),
                self.filter_options[list_filter.param],
            )
        return queryset.distinct()

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        user = self.request.user
        can_write = self.can_write(user)
        actions = [a for a in self.get_row_actions() if can_write or not a.requires_write]
        query = self.request.GET.copy()
        query.pop("page", None)
        create_url_name = self.get_create_url_name()
        context.update(
            page_title=self.model._meta.verbose_name_plural,
            columns=self.columns,
            rows=[self._row(obj, actions, user) for obj in context["object_list"]],
            has_actions=bool(actions),
            search=self.get_search_term(),
            searchable=bool(self.search_fields),
            filters=[
                (f, self.filter_options[f.param], self.request.GET.get(f.param, ""))
                for f in self.filters
            ],
            querystring=query.urlencode(),
            is_filtered=bool(query),
            create_url=reverse(create_url_name) if (can_write and create_url_name) else None,
            empty_text=self.empty_text,
        )
        return context

    def get_row_badge(self, obj) -> str | None:
        """Label of the pill shown on a row that is out of use, or ``None``.

        Such a row is also muted. Archivable rows say "Archived"; a section
        whose records go out of use another way overrides this hook.
        """
        return _("Archived") if getattr(obj, "is_archived", False) else None

    def _row(self, obj, actions: list[RowAction], user) -> dict[str, Any]:
        badge = self.get_row_badge(obj)
        return {
            "object": obj,
            "cells": [column.render(obj) for column in self.columns],
            "badge": badge,
            "muted": badge is not None,
            "actions": [(a, a.url(obj)) for a in actions if a.visible(obj, user)],
        }


def _not_archived(obj, user) -> bool:
    return not obj.is_archived


def _archived(obj, user) -> bool:
    return obj.is_archived


class ArchivableListView(FilteredListView):
    """List of an ``AuditedModel`` with edit / archive / restore row actions.

    Set ``url_prefix = "catalog:branch"``; the URL names
    ``<prefix>_list|_create|_update|_archive|_restore`` are derived from it and
    registered by ``apps.ui.urls.archivable_urls``.
    """

    url_prefix: str = ""

    def get_url_prefix(self) -> str:
        if ":" not in self.url_prefix:
            raise ImproperlyConfigured(
                f"{type(self).__name__}.url_prefix must look like 'namespace:name'."
            )
        return self.url_prefix

    def get_list_url_name(self) -> str:
        return f"{self.get_url_prefix()}_list"

    def get_create_url_name(self) -> str:
        return f"{self.get_url_prefix()}_create"

    def show_archived(self) -> bool:
        return self.request.GET.get("archived") == "1"

    def get_base_queryset(self) -> QuerySet:
        manager = self.model.all_objects if self.show_archived() else self.model.objects
        return manager.all()

    def get_row_actions(self) -> tuple[RowAction, ...]:
        prefix = self.get_url_prefix()
        return (
            RowAction(
                label=gettext_lazy("Edit"), url_name=f"{prefix}_update", visible=_not_archived
            ),
            RowAction(
                label=gettext_lazy("Archive"),
                url_name=f"{prefix}_archive",
                method="post",
                style="btn btn-danger",
                confirm=gettext_lazy("Move this record to the archive?"),
                visible=_not_archived,
            ),
            RowAction(
                label=gettext_lazy("Restore"),
                url_name=f"{prefix}_restore",
                method="post",
                visible=_archived,
            ),
        )

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["archive_toggle"] = True
        context["show_archived"] = self.show_archived()
        return context


# --- forms ---------------------------------------------------------------


class WriteFormView(WriteRequiredMixin, ScreenMixin):
    template_name = "ui/form.html"
    success_message: str = gettext_lazy("Saved.")

    def get_success_url(self) -> str:
        return self.get_list_url()

    def form_valid(self, form: BaseModelForm) -> HttpResponse:
        response = super().form_valid(form)
        messages.success(self.request, self.success_message)
        return response


class WriteCreateView(WriteFormView, CreateView):
    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["page_title"] = _("Add: %(what)s") % {"what": self.model._meta.verbose_name}
        return context


class WriteUpdateView(WriteFormView, UpdateView):
    """Edits rows visible through the default manager; for archivable models
    that excludes archived rows (404), so they must be restored first."""

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["page_title"] = _("Edit: %(what)s") % {"what": self.object}
        return context


# --- POST row actions ----------------------------------------------------


class RowActionView(WriteRequiredMixin, ScreenMixin, SingleObjectMixin, View):
    """POST-only action on one row, then back to the list (query string kept)."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        self.object = self.get_object()
        self.perform(self.object)
        return redirect_back(request, self.get_list_url())

    def perform(self, obj) -> None:
        raise NotImplementedError


class ArchiveView(RowActionView):
    def get_queryset(self) -> QuerySet:
        return self.model.all_objects.all()

    def perform(self, obj) -> None:
        if obj.archive(by=self.request.user):
            messages.success(self.request, _("“%(obj)s” moved to the archive.") % {"obj": obj})


class RestoreView(RowActionView):
    def get_queryset(self) -> QuerySet:
        return self.model.all_objects.all()

    def perform(self, obj) -> None:
        try:
            restored = obj.restore(by=self.request.user)
        except ValidationError as error:
            messages.error(
                self.request,
                _("“%(obj)s” cannot be restored: %(reason)s")
                % {"obj": obj, "reason": " ".join(error.messages)},
            )
            return
        if restored:
            messages.success(self.request, _("“%(obj)s” restored.") % {"obj": obj})
