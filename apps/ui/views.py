"""Generic CRM screens: filtered lists, record cards, forms and POST row actions.

Access: ``read_roles`` (every staff role by default) may open lists and cards;
``write_roles`` (administrators by default) may add, edit, archive and
restore. A section declares both once on its section class (a
``SectionAccessMixin`` + ``ScreenMixin`` subclass with ``url_prefix``) and
every list, card, form and action view of the section inherits them, so
screens never show buttons the target views would refuse.
``apps.ui.urls.archivable_urls`` configures the generic views from the list
view; a section with its own create / update / archive / restore / card
behaviour passes subclasses that inherit the same section class.
"""

from __future__ import annotations

from collections.abc import Iterable
from functools import cached_property
from typing import Any

from django.contrib import messages
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import transaction
from django.db.models import Model, Q, QuerySet
from django.forms import BaseModelForm
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views import View
from django.views.generic import CreateView, DetailView, ListView, UpdateView
from django.views.generic.detail import SingleObjectMixin

from apps.accounts.access import RoleRequiredMixin
from apps.accounts.roles import Role, can_act_as

from .forms import ArchivingInlineFormSet
from .history import history_entries
from .listing import Column, ListFilter, Option, RowAction
from .routing import screen_url_name

ANY_STAFF_ROLE: tuple[Role, ...] = tuple(Role)


class SectionAccessMixin:
    """Who may read and who may change data on a section's screens.

    Every screen of a section inherits both, so a list or card can decide which
    buttons to show with the same rule the target views enforce.
    """

    read_roles: tuple[Role, ...] = ANY_STAFF_ROLE
    write_roles: tuple[Role, ...] = (Role.ADMIN,)

    def can_read(self, user) -> bool:
        return can_act_as(user, *self.read_roles)

    def can_write(self, user) -> bool:
        return can_act_as(user, *self.write_roles)


class ReadRequiredMixin(SectionAccessMixin, RoleRequiredMixin):
    @property
    def allowed_roles(self) -> tuple[Role, ...]:  # type: ignore[override]
        return self.read_roles


class WriteRequiredMixin(SectionAccessMixin, RoleRequiredMixin):
    @property
    def allowed_roles(self) -> tuple[Role, ...]:  # type: ignore[override]
        return self.write_roles


class ScreenMixin:
    """What every screen of a section shares: header section, sidebar, URL names.

    Each section defines one subclass (e.g. ``StudentSection``) that all its
    views inherit. ``section_key`` names the header link marked as current
    (see ``apps.ui.navigation``); ``nav_template`` / ``nav_key`` drive the
    optional sidebar. ``url_prefix = "namespace:name"`` names the section's
    screens (``<prefix>_list``, ``<prefix>_update``, ...; see
    ``apps.ui.routing``); a section whose list is named otherwise sets
    ``list_url_name`` instead.
    """

    section_key: str = ""
    nav_template: str | None = None
    nav_key: str = ""
    url_prefix: str = ""
    list_url_name: str = ""

    def get_url_prefix(self) -> str:
        if not self.url_prefix:
            raise ImproperlyConfigured(f"{type(self).__name__} must set url_prefix.")
        return self.url_prefix

    def url_name(self, screen: str) -> str:
        return screen_url_name(
            self.get_url_prefix(), screen, owner=f"{type(self).__name__}.url_prefix"
        )

    def get_list_url_name(self) -> str:
        if self.list_url_name:
            return self.list_url_name
        if self.url_prefix:
            return self.url_name("list")
        raise ImproperlyConfigured(f"{type(self).__name__} must set url_prefix or list_url_name.")

    def get_list_url(self) -> str:
        return reverse(self.get_list_url_name())

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context.update(
            section_key=self.section_key,
            nav_template=self.nav_template,
            nav_key=self.nav_key,
            list_url=self.get_list_url(),
        )
        return context


def redirect_back(request: HttpRequest, url: str, *, keep_query: bool = True) -> HttpResponse:
    """Redirect to ``url``, keeping the current query string unless told not to; HTMX-aware."""
    if keep_query and request.GET:
        url = f"{url}?{request.GET.urlencode()}"
    if request.headers.get("HX-Request") == "true":
        response = HttpResponse()
        response["HX-Redirect"] = url
        return response
    return HttpResponseRedirect(url)


# --- lists ---------------------------------------------------------------


class FilteredListView(ReadRequiredMixin, ScreenMixin, ListView):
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

    def is_searchable(self) -> bool:
        """Whether the list shows a search box: it has ``search_fields`` or
        overrides ``get_search_condition`` (the one search hook)."""
        overrides_condition = (
            type(self).get_search_condition is not FilteredListView.get_search_condition
        )
        return bool(self.search_fields) or overrides_condition

    def get_search_condition(self, term: str) -> Q:
        """Rows matching the search box; by default ``term`` in any ``search_fields``.

        Override for searches the field list cannot express (several words,
        normalised phone numbers, ...). The result is filtered once and
        de-duplicated, so joins over to-many relations are safe.
        """
        condition = Q()
        for field_name in self.search_fields:
            condition |= Q(**{f"{field_name}__icontains": term})
        return condition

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
        if term and self.is_searchable():
            queryset = queryset.filter(self.get_search_condition(term))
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
            searchable=self.is_searchable(),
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
            "cells": [
                {"value": column.render(obj), "url": column.url(obj)} for column in self.columns
            ],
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

    Set ``url_prefix = "catalog:branch"``; ``apps.ui.urls.archivable_urls``
    registers the screens it links to. A section with record cards links a
    column to the card (``Column(link=...)``).
    """

    def get_create_url_name(self) -> str:
        return self.url_name("create")

    def show_archived(self) -> bool:
        return self.request.GET.get("archived") == "1"

    def get_base_queryset(self) -> QuerySet:
        manager = self.model.all_objects if self.show_archived() else self.model.objects
        return manager.all()

    def get_row_actions(self) -> tuple[RowAction, ...]:
        return (
            RowAction(
                label=gettext_lazy("Edit"), url_name=self.url_name("update"), visible=_not_archived
            ),
            RowAction(
                label=gettext_lazy("Archive"),
                url_name=self.url_name("archive"),
                method="post",
                style="btn btn-danger",
                confirm=gettext_lazy("Move this record to the archive?"),
                visible=_not_archived,
            ),
            RowAction(
                label=gettext_lazy("Restore"),
                url_name=self.url_name("restore"),
                method="post",
                visible=_archived,
            ),
        )

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["archive_toggle"] = True
        context["show_archived"] = self.show_archived()
        return context


# --- record cards --------------------------------------------------------


class ArchivableDetailView(ReadRequiredMixin, ScreenMixin, DetailView):
    """The card of one archivable record: details, then its change history.

    Archived records open too (muted badge, "Restore" instead of "Edit" /
    "Archive"), so "Show archive" on the list never leads to a 404. Write
    buttons appear only for ``write_roles``. Subclasses fill the
    ``card_main`` / ``card_aside`` blocks of ``ui/detail.html`` and add child
    rows whose changes belong on the card with ``get_history_records``.
    Archive / Restore pressed on the card come back to it (``next``).
    """

    template_name = "ui/detail.html"

    def get_queryset(self) -> QuerySet:
        return self.model.all_objects.all()

    def get_history_records(self) -> Iterable[Model]:
        return (self.object,)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        obj = self.object
        can_write = self.can_write(self.request.user)
        context.update(
            page_title=str(obj),
            is_archived=obj.is_archived,
            edit_url=self._url("update", can_write and not obj.is_archived),
            archive_url=self._url("archive", can_write and not obj.is_archived),
            restore_url=self._url("restore", can_write and obj.is_archived),
            history=history_entries(*self.get_history_records()),
        )
        return context

    def _url(self, screen: str, allowed: bool) -> str | None:
        return reverse(self.url_name(screen), args=[self.object.pk]) if allowed else None


# --- forms ---------------------------------------------------------------


class WriteFormView(WriteRequiredMixin, ScreenMixin):
    template_name = "ui/form.html"
    success_message: str = gettext_lazy("Saved.")

    def get_success_url(self) -> str:
        return self.get_list_url()

    def get_cancel_url(self) -> str:
        return self.get_list_url()

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["cancel_url"] = self.get_cancel_url()
        return context

    def form_valid(self, form: BaseModelForm) -> HttpResponse:
        with transaction.atomic():
            self.object = self.save_forms(form)
        messages.success(self.request, self.success_message)
        return HttpResponseRedirect(self.get_success_url())

    def save_forms(self, form: BaseModelForm) -> Model:
        """Persist a valid submission (runs in one transaction); returns the saved object."""
        return form.save()


class InlineFormsetMixin:
    """Put before ``WriteCreateView`` / ``WriteUpdateView``: the form is saved
    together with an inline formset of child rows (a student's contacts).

    ``formset_class`` is built with ``inlineformset_factory(...,
    formset=ArchivingInlineFormSet)``; rows removed in the form are archived on
    behalf of the signed-in user. The page re-renders with both sets of errors
    unless both are valid; then parent and children are saved atomically.
    The template renders ``formset`` (``components/formset.html``).
    """

    formset_class: type[ArchivingInlineFormSet] | None = None

    def get_formset_class(self) -> type[ArchivingInlineFormSet]:
        if self.formset_class is None:
            raise ImproperlyConfigured(f"{type(self).__name__} must set formset_class.")
        return self.formset_class

    def get_formset_kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "instance": self.object if self.object is not None else self.model(),
            "actor": self.request.user,
        }
        if self.request.method == "POST":
            kwargs.update(data=self.request.POST, files=self.request.FILES)
        return kwargs

    @cached_property
    def formset(self) -> ArchivingInlineFormSet:
        return self.get_formset_class()(**self.get_formset_kwargs())

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["formset"] = self.formset
        return context

    def form_valid(self, form: BaseModelForm) -> HttpResponse:
        if not self.formset.is_valid():
            return self.form_invalid(form)
        return super().form_valid(form)

    def save_forms(self, form: BaseModelForm) -> Model:
        obj = super().save_forms(form)
        self.formset.instance = obj
        self.formset.save()
        return obj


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
    """POST-only action on one row, then back where it was started.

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
        next_url = self.request.POST.get("next", "")
        is_safe = url_has_allowed_host_and_scheme(
            next_url,
            allowed_hosts={self.request.get_host()},
            require_https=self.request.is_secure(),
        )
        return next_url if next_url and is_safe else None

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
