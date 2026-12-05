"""Generic CRM screens: filtered lists, record cards, forms and POST row actions.

Access: ``read_roles`` (every staff role by default) may open lists and cards;
``write_roles`` (administrators by default) may add, edit and archive;
``restore_roles`` (administrators by default, SPEC §6.1) may restore. Which
*rows* a user reaches is decided by ``scope_queryset`` (all rows by default; a
teacher sees only their own groups). A section declares all of this once on
its section class (a ``SectionAccessMixin`` + ``ScreenMixin`` subclass with
``url_prefix``) and every list, card, form and action view of the section
inherits it, so screens never show buttons the target views would refuse and
no screen reaches a row outside the user's scope.
``apps.ui.urls.archivable_urls(section=...)`` builds the generic views on the
section class; a section with its own create / update / archive / restore /
card behaviour passes subclasses that inherit the same section class.
"""

from __future__ import annotations

from collections.abc import Iterable
from functools import cached_property
from typing import Any
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import transaction
from django.db.models import Model, Q, QuerySet
from django.forms import BaseModelForm
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import reverse
from django.utils.cache import patch_vary_headers
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.text import capfirst
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views import View
from django.views.generic import CreateView, DetailView, ListView, UpdateView
from django.views.generic.detail import SingleObjectMixin

from apps.accounts.access import RoleRequiredMixin
from apps.accounts.roles import Role, can_act_as
from apps.core.archiving import restore_record
from apps.realtime.topics import topic_for

from .bulk import bulk_actions_for
from .card_regions import RenderedRegion, card_regions_for
from .forms import ArchivingInlineFormSet, add_validation_error
from .history import HistoryEntry, Withheld, field_names, history_entries
from .listing import (
    Access,
    BulkAction,
    Column,
    ListFilter,
    Option,
    RowAction,
    list_column_addons_for,
    render_row,
)
from .routing import screen_url_name
from .saved_views import change_saved_view, saved_view_context
from .signals import record_viewed
from .versions import VersionedModelUpdateMixin

ANY_STAFF_ROLE: tuple[Role, ...] = tuple(Role)


class SectionAccessMixin:
    """Who may read, change and restore data on a section's screens, and which rows.

    Every screen of a section inherits these, so a list or card can decide
    which buttons to show with the same rule the target views enforce.

    ``scope_queryset(queryset, user)`` narrows any queryset of the section's
    model to the rows ``user`` may reach. Every generic screen fetches through
    it (lists, cards, forms, row actions, comment endpoints), so a row outside
    the scope is a 404 everywhere. An override must fail closed: return
    ``queryset.none()`` for users it does not know how to scope.
    """

    read_roles: tuple[Role, ...] = ANY_STAFF_ROLE
    write_roles: tuple[Role, ...] = (Role.ADMIN,)
    restore_roles: tuple[Role, ...] = (Role.ADMIN,)

    @classmethod
    def scope_queryset(cls, queryset: QuerySet, user) -> QuerySet:
        """The rows of ``queryset`` that ``user`` may reach (default: all of them)."""
        return queryset

    @classmethod
    def is_scoped(cls) -> bool:
        """Whether the section narrows rows per user (overrides ``scope_queryset``)."""
        return cls.scope_queryset.__func__ is not SectionAccessMixin.scope_queryset.__func__

    def can_read(self, user) -> bool:
        return can_act_as(user, *self.read_roles)

    def can_write(self, user) -> bool:
        return can_act_as(user, *self.write_roles)

    def can_restore(self, user) -> bool:
        return can_act_as(user, *self.restore_roles)


class ScopedObjectMixin(SectionAccessMixin):
    """Single-object screens: the object is looked up inside ``scope_queryset``.

    Overrides ``get_object`` rather than ``get_queryset`` so a subclass that
    customises its queryset (``select_related``, archived rows) stays scoped.
    """

    def get_object(self, queryset: QuerySet | None = None) -> Model:
        if queryset is None:
            queryset = self.get_queryset()
        return super().get_object(self.scope_queryset(queryset, self.request.user))


class ReadRequiredMixin(SectionAccessMixin, RoleRequiredMixin):
    @property
    def allowed_roles(self) -> tuple[Role, ...]:  # type: ignore[override]
        return self.read_roles


class WriteRequiredMixin(SectionAccessMixin, RoleRequiredMixin):
    @property
    def allowed_roles(self) -> tuple[Role, ...]:  # type: ignore[override]
        return self.write_roles


class RestoreRequiredMixin(SectionAccessMixin, RoleRequiredMixin):
    @property
    def allowed_roles(self) -> tuple[Role, ...]:  # type: ignore[override]
        return self.restore_roles


def list_total(headers, label_of_column, *, label, value, style="") -> dict[str, Any]:
    """The total row under one column of a list (templates/ui/total_footer.html).

    ``label_of_column`` names the column the value stands under; the label
    fills the columns before it, an empty cell the ones after.
    """
    index = next(i for i, header in enumerate(headers) if header["label"] == label_of_column)
    return {
        "label": label,
        "value": value,
        "style": style,
        "before": index,
        "after": len(headers) - index - 1,
    }


class ScreenMixin:
    """What every screen of a section shares: menu position, tabs, URL names.

    Each section defines one subclass (e.g. ``StudentSection``) that all its
    views inherit. ``section_key`` and ``nav_key`` mark the current link of the
    app menu (see ``apps.ui.navigation``); ``section_tabs`` (optional) names a
    template of tabs shown above the page (reference data).
    ``url_prefix = "namespace:name"`` names the section's screens
    (``<prefix>_list``, ``<prefix>_update``, ...; see ``apps.ui.routing``); a
    section whose list is named otherwise sets ``list_url_name`` instead.
    """

    section_key: str = ""
    section_tabs: str | None = None
    nav_key: str = ""
    url_prefix: str = ""
    list_url_name: str = ""
    live_fragments: dict[str, str] = {}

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

    def list_crumb(self) -> dict[str, str]:
        """The first step of the breadcrumbs above a card or a form: back to the list."""
        model = getattr(self, "model", None)
        label = capfirst(model._meta.verbose_name_plural) if model is not None else ""
        return {"label": label, "url": self.get_list_url()}

    def live_target(self) -> str | None:
        if (
            self.request.headers.get("HX-Request") == "true"
            and self.request.headers.get("X-CRM-Live") == "1"
        ):
            return self.request.headers.get("HX-Target")
        return None

    def render_to_response(self, context, **response_kwargs):
        target = self.live_target()
        if target:
            name = self.live_fragments.get(target)
            if name is None:
                for region in context.get("card_regions", ()):
                    if region.fragment_id == target:
                        name = region.template_name
                        context["region"] = region.content.context
                        break
            if name is None:
                raise Http404
            response = self.response_class(self.request, name, context, **response_kwargs)
            response["Cache-Control"] = "private, no-store"
        else:
            response = super().render_to_response(context, **response_kwargs)
        if self.live_fragments or self.show_live_regions:
            patch_vary_headers(response, ("HX-Request", "HX-Target", "X-CRM-Live"))
        return response

    show_live_regions = False

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context.update(
            section_key=self.section_key,
            section_tabs=self.section_tabs,
            nav_key=self.nav_key,
            list_url=self.get_list_url(),
        )
        return context


def safe_next_url(request: HttpRequest, next_url: str | None) -> str | None:
    """``next_url`` if it is a page of this site (a ``next`` sent back by a card), else ``None``."""
    if not next_url:
        return None
    is_safe = url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    )
    return next_url if is_safe else None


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
    # Text of the add button (default «Add»), e.g. "Book a room".
    create_label: str | None = None
    empty_text: str = gettext_lazy("Nothing here yet.")
    select_related: tuple[str, ...] = ()
    prefetch_related: tuple[str, ...] = ()

    def get_create_url_name(self) -> str | None:
        return self.create_url_name

    def get_saved_view_extra_params(self) -> dict[str, str]:
        return {}

    def saved_view_query(self, view) -> str:
        """The query a saved view applies for this reader; a section may narrow it."""
        return view.query

    def get_saved_view_query(self) -> str:
        keys = {"sort", *(list_filter.param for list_filter in self.filters)}
        params = {key: value for key in keys if (value := self.request.GET.get(key))}
        if self.is_searchable() and (term := self.get_search_term()):
            params["q"] = term
        params.update(self.get_saved_view_extra_params())
        return urlencode(sorted(params.items()))

    def post(self, request, *args, **kwargs):
        return change_saved_view(
            request, self.get_list_url_name(), self.get_list_url(), self.get_saved_view_query()
        )

    def get_bulk_actions(self) -> tuple[BulkAction, ...]:
        return bulk_actions_for(self.get_list_url_name(), self.request.user)

    def get_row_actions(self) -> tuple[RowAction, ...]:
        return ()

    def get_base_columns(self) -> tuple[Column, ...]:
        """The list's own columns before registered addons (default: ``columns``)."""
        return self.columns

    def get_columns(self) -> tuple[Column, ...]:
        """The columns shown to the signed-in user, including registered addons."""
        columns = list(self.get_base_columns())
        for addon in list_column_addons_for(self.get_list_url_name()):
            if addon.position is None:
                columns.append(addon.column)
            else:
                columns.insert(addon.position, addon.column)
        return tuple(columns)

    def prepare_list_objects(self, objects: list[Model]) -> None:
        """Run bulk loaders registered by list-column addons for ``objects``."""
        for addon in list_column_addons_for(self.get_list_url_name()):
            if addon.prepare is not None:
                addon.prepare(objects, self.request.user)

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
        """Each filter's options for the signed-in user, computed once per request."""
        user = self.request.user
        return {f.param: f.options(user) for f in self.filters}

    def get_queryset(self) -> QuerySet:
        # Scoped here, around whatever the base queryset is, so a list that
        # overrides ``get_base_queryset`` cannot skip the section's scope.
        queryset = self.scope_queryset(self.get_base_queryset(), self.request.user)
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
        queryset = queryset.distinct()
        if sorting := self.chosen_sort():
            # A plain lookup string: a relation sorts by its model's own ordering
            # (a teacher by name, not by id).
            field, descending = sorting
            queryset = queryset.order_by(
                f"-{field}" if descending else field, "-pk" if descending else "pk"
            )
        return queryset

    def chosen_sort(self) -> tuple[str, bool] | None:
        """``(field, descending)`` from ``?sort=<column>`` / ``?sort=-<column>``
        (a column's position in ``get_columns()``), or ``None``: the list's own order."""
        raw = self.request.GET.get("sort", "")
        descending = raw.startswith("-")
        index = raw.lstrip("-")
        if not index.isdecimal():
            return None
        columns = self.get_columns()
        if int(index) >= len(columns):
            return None
        field = columns[int(index)].sort_field(self.model)
        return (field, descending) if field else None

    def sort_headers(self, columns) -> list[dict[str, Any]]:
        """Each column's header: label, the link that sorts by it (or ``None``)
        and the current direction (``"ascending"`` / ``"descending"`` / ``""``)."""
        raw = self.request.GET.get("sort", "")
        query = self.request.GET.copy()
        query.pop("page", None)
        headers = []
        for index, column in enumerate(columns):
            current = ""
            if raw.lstrip("-") == str(index):
                current = "descending" if raw.startswith("-") else "ascending"
            url = None
            if column.sort_field(self.model):
                query["sort"] = f"-{index}" if current == "ascending" else str(index)
                url = "?" + query.urlencode()
            headers.append(
                {"label": column.label, "url": url, "direction": current, "numeric": column.numeric}
            )
        return headers

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        user = self.request.user
        actions = [a for a in self.get_row_actions() if self.permits(a.requires, user)]
        query = self.request.GET.copy()
        query.pop("page", None)
        create_url_name = self.get_create_url_name()
        columns = self.get_columns()
        object_list = list(context["object_list"])
        self.prepare_list_objects(object_list)
        page_obj = context.get("page_obj")
        start = page_obj.start_index() if page_obj is not None else 1
        context.update(
            page_title=self.model._meta.verbose_name_plural,
            columns=columns,
            headers=self.sort_headers(columns),
            rows=[
                self._row(obj, columns, actions, user, row_number=index)
                for index, obj in enumerate(object_list, start=start)
            ],
            has_actions=bool(actions),
            search=self.get_search_term(),
            searchable=self.is_searchable(),
            filters=[
                (f, self.filter_options[f.param], self.request.GET.get(f.param, ""))
                for f in self.filters
                if self.filter_options[f.param]  # a filter with no options for this user
            ],
            querystring=query.urlencode(),
            is_filtered=bool(query),
            create_url=(
                reverse(create_url_name) if (self.can_write(user) and create_url_name) else None
            ),
            empty_text=self.empty_text,
            create_label=self.create_label,
            bulk_actions=self.get_bulk_actions(),
        )
        if not self.live_target():
            context["saved_views"] = saved_view_context(
                self.request,
                self.get_list_url_name(),
                context["list_url"],
                self.get_saved_view_query(),
                query_for=self.saved_view_query,
            )
        return context

    def permits(self, access: Access, user) -> bool:
        """Whether ``user`` holds the roles a row action of this ``access`` needs."""
        return {
            Access.READ: self.can_read,
            Access.WRITE: self.can_write,
            Access.RESTORE: self.can_restore,
        }[access](user)

    def get_row_badge(self, obj) -> str | None:
        """Label of the pill shown on a row that is out of use, or ``None``.

        Such a row is also muted. Archivable rows say "Archived"; a section
        whose records go out of use another way overrides this hook.
        """
        return _("Archived") if getattr(obj, "is_archived", False) else None

    def _row(
        self,
        obj,
        columns: Iterable[Column],
        actions: list[RowAction],
        user,
        *,
        row_number: int | None = None,
    ) -> dict:
        return render_row(
            obj, columns, actions, user, badge=self.get_row_badge(obj), row_number=row_number
        )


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

    def get_saved_view_extra_params(self) -> dict[str, str]:
        params = super().get_saved_view_extra_params()
        if self.show_archived():
            params["archived"] = "1"
        return params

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
                requires=Access.RESTORE,
                visible=_archived,
            ),
        )

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["archive_toggle"] = True
        context["show_archived"] = self.show_archived()
        return context


# --- record cards --------------------------------------------------------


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
        try:
            with transaction.atomic():
                self.check_version(form)
                saved = self.save_forms(form)
        except ValidationError as error:
            add_validation_error(form, error)
            return self.form_invalid(form)
        self.object = saved
        messages.success(self.request, self.success_message)
        return HttpResponseRedirect(self.get_success_url())

    def check_version(self, form: BaseModelForm) -> None:
        """Generic edits lock here. Domain services check under their own locks."""

    def save_forms(self, form: BaseModelForm) -> Model:
        """Persist a valid submission (runs in one transaction); returns the saved object.

        A ``ValidationError`` raised here (a rule re-checked under a lock, a
        refusal of a service) rolls the transaction back and is shown on the
        form, next to the fields it names.
        """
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

    def check_version(self, form: BaseModelForm) -> None:
        super().check_version(form)
        self.formset.check_versions()

    def save_forms(self, form: BaseModelForm) -> Model:
        obj = super().save_forms(form)
        self.formset.instance = obj
        self.formset.save()
        return obj


class WriteCreateView(WriteFormView, CreateView):
    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["page_title"] = getattr(self.model, "create_title", None) or (
            _("New %(name)s") % {"name": self.model._meta.verbose_name}
        )
        context["breadcrumbs"] = [self.list_crumb()]
        return context


class WriteUpdateView(ScopedObjectMixin, VersionedModelUpdateMixin, WriteFormView, UpdateView):
    """Edits rows visible through the default manager and the section's scope;
    for archivable models that excludes archived rows (404), so they must be
    restored first."""

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["page_title"] = _("Edit: %(what)s") % {"what": self.object}
        crumbs = [self.list_crumb()]
        if hasattr(self.object, "get_absolute_url"):
            crumbs.append({"label": str(self.object), "url": self.object.get_absolute_url()})
        context["breadcrumbs"] = crumbs
        return context


# --- POST row actions ----------------------------------------------------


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
