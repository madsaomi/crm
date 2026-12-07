"""Filtered and archivable lists."""

from __future__ import annotations

from collections.abc import Iterable
from functools import cached_property
from typing import Any
from urllib.parse import urlencode

from django.db.models import Model, Q, QuerySet
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.generic import ListView

from ..bulk import bulk_actions_for
from ..listing import (
    Access,
    BulkAction,
    Column,
    ListFilter,
    Option,
    RowAction,
    list_column_addons_for,
    render_row,
)
from ..saved_views import change_saved_view, saved_view_context
from .access import ReadRequiredMixin
from .screen import ScreenMixin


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
