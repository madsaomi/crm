"""Declarative pieces a list screen is built from: columns, filters and actions."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal

from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import ImproperlyConfigured
from django.db.models import Model, Q, QuerySet
from django.urls import reverse
from django.utils.functional import Promise

Label = str | Promise
Option = tuple[str, Label]


class Access(StrEnum):
    """Which of the section's role sets an action needs (see ``SectionAccessMixin``)."""

    READ = "read"
    WRITE = "write"
    RESTORE = "restore"


def _always(obj: Model, user: AbstractBaseUser) -> bool:
    return True


def render_row(
    obj, columns, actions, user, *, badge=None, row_number: int | None = None
) -> dict:
    badge_index = next(
        (idx for idx, column in enumerate(columns) if not column.row_number),
        0,
    )
    return {
        "object": obj,
        "cells": [
            {
                "value": column.render(obj, row_number=row_number),
                "url": column.url(obj),
                "badge": column.badge_for(obj),
                "badge_style": column.badge_style_for(obj),
                "row_badge": badge if idx == badge_index else None,
                "template_name": column.template_name,
                "numeric": column.numeric,
                "nowrap": column.nowrap,
                "row_number": column.row_number,
            }
            for idx, column in enumerate(columns)
        ],
        "badge": badge,
        "muted": badge is not None,
        "actions": [(action, action.url(obj)) for action in actions if action.visible(obj, user)],
    }


@dataclass(frozen=True, kw_only=True)
class Column:
    """A table column. ``value`` is an attribute name or a callable taking the row object.

    ``link``, when given, takes the row object and returns the URL the cell
    links to (the list template renders the ``<a>``, so the value stays
    escaped). Return ``None`` for rows without a link.

    ``badge``, when given, takes the row object and returns the label of a
    pill shown after the value (``"No seats"`` on a full group), or ``None``.
    Unlike the row badge it does not mute the row. ``badge_style`` names the
    pill's extra classes (``"badge-alert"`` for something to act on; the
    default when a badge is shown).

    ``sort`` names the field (a lookup path such as ``"student__last_name"``)
    the list orders by when the column's header is clicked. A column whose
    ``value`` is the name of a plain model field sorts by that field without
    it; a computed column without ``sort`` is not sortable.
    """

    label: Label
    value: str | Callable[[Any], Any]
    link: Callable[[Any], str | None] | None = None
    badge: Callable[[Any], Label | None] | None = None
    badge_style: Callable[[Any], str] | None = None
    template_name: str | None = None
    sort: str | None = None
    numeric: bool = False
    nowrap: bool = False
    row_number: bool = False

    def sort_field(self, model: type[Model]) -> str | None:
        """What a click on the header orders by, or ``None`` (not sortable)."""
        if self.sort:
            return self.sort
        if isinstance(self.value, str) and self.value:
            try:
                field = model._meta.get_field(self.value)
            except Exception:  # a property or a method, not a column
                return None
            return self.value if getattr(field, "concrete", False) else None
        return None

    def render(self, obj: Model, *, row_number: int | None = None) -> Any:
        if self.row_number:
            return row_number if row_number is not None else ""
        if callable(self.value):
            return self.value(obj)
        return getattr(obj, self.value)

    def url(self, obj: Model) -> str | None:
        return self.link(obj) if self.link else None

    def badge_for(self, obj: Model) -> Label | None:
        return self.badge(obj) if self.badge else None

    def badge_style_for(self, obj: Model) -> str:
        return self.badge_style(obj) if self.badge_style else "badge-alert"


@dataclass(frozen=True, kw_only=True)
class ListFilter:
    """A ``<select>`` above the table that narrows the queryset.

    ``choices(user)`` returns ``(value, label)`` pairs for the signed-in user
    and may query the database, so a section can offer only what the user may
    see (a teacher's own name) or something personal ("My groups"). The list
    view calls ``options(user)`` once per request and passes the result to
    ``apply()``; a filter without options is not shown.

    ``lookup`` is the queryset filter keyword the chosen value is passed to,
    or a callable turning the chosen value into a ``Q`` (for values no single
    lookup expresses, e.g. "other days"). Values that are not among the
    options are ignored.
    """

    param: str
    label: Label
    lookup: str | Callable[[str], Q]
    choices: Callable[[AbstractBaseUser], Iterable[tuple[Any, Label]]]

    def options(self, user: AbstractBaseUser) -> list[Option]:
        return [(str(value), label) for value, label in self.choices(user)]

    def apply(self, queryset: QuerySet, raw_value: str | None, options: list[Option]) -> QuerySet:
        if not (raw_value and any(raw_value == value for value, _ in options)):
            return queryset
        if callable(self.lookup):
            return queryset.filter(self.lookup(raw_value))
        return queryset.filter(**{self.lookup: raw_value})


@dataclass(frozen=True, kw_only=True)
class BulkAction:
    label: Label
    url: str
    modal: bool = False


@dataclass(frozen=True, kw_only=True)
class RowAction:
    """A per-row link (``method="get"``) or POST button (``method="post"``).

    The target is ``url_name`` reversed with the row's pk, or ``url_for(obj)``
    for anything else (a child row's action nested under its parent's route).
    ``visible`` decides per row and user whether the action is shown; POST
    actions may ask for confirmation first. ``requires`` names the section's
    role set the action needs (``write_roles`` by default, ``restore_roles``
    for "Restore"); the target views refuse everyone else anyway.

    Rendered by ``components/row_actions.html``; on a record card pass
    ``next`` so POST actions on child rows come back to the card.
    """

    label: Label
    url_name: str | None = None
    url_for: Callable[[Any], str] | None = None
    method: Literal["get", "post"] = "get"
    style: str = "btn"
    confirm: Label | None = None
    versioned: bool = False  # POST the displayed record's version with the action.
    modal: bool = False  # A GET form that opens in the modal window (apps/ui/modal.py).
    requires: Access = Access.WRITE
    visible: Callable[[Model, AbstractBaseUser], bool] = _always

    def __post_init__(self) -> None:
        if (self.url_name is None) == (self.url_for is None):
            raise ImproperlyConfigured(
                f"RowAction {self.label!r}: give exactly one of url_name and url_for."
            )

    def url(self, obj: Model) -> str:
        if self.url_for is not None:
            return self.url_for(obj)
        return reverse(self.url_name, args=[obj.pk])


@dataclass(frozen=True, kw_only=True)
class ListColumnAddon:
    """An extra column an upper app plugs into another app's list screen."""

    list_url_name: str
    column: Column
    position: int | None = None
    prepare: Callable[[list[Any], AbstractBaseUser], None] | None = None


_COLUMN_ADDONS: dict[str, list[ListColumnAddon]] = {}


def register_list_column(addon: ListColumnAddon) -> None:
    """Register an extra column for ``addon.list_url_name``."""
    _COLUMN_ADDONS.setdefault(addon.list_url_name, []).append(addon)


def list_column_addons_for(list_url_name: str) -> tuple[ListColumnAddon, ...]:
    """Return registered extra columns for ``list_url_name``."""
    return tuple(_COLUMN_ADDONS.get(list_url_name, ()))
