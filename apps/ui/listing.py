"""Declarative pieces a list screen is built from: columns, filters, row actions."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Literal

from django.contrib.auth.base_user import AbstractBaseUser
from django.db.models import Model, QuerySet
from django.urls import reverse
from django.utils.functional import Promise

Label = str | Promise
Option = tuple[str, Label]


def _always(obj: Model, user: AbstractBaseUser) -> bool:
    return True


@dataclass(frozen=True, kw_only=True)
class Column:
    """A table column. ``value`` is an attribute name or a callable taking the row object.

    ``link``, when given, takes the row object and returns the URL the cell
    links to (the list template renders the ``<a>``, so the value stays
    escaped). Return ``None`` for rows without a link.
    """

    label: Label
    value: str | Callable[[Any], Any]
    link: Callable[[Any], str | None] | None = None

    def render(self, obj: Model) -> Any:
        if callable(self.value):
            return self.value(obj)
        return getattr(obj, self.value)

    def url(self, obj: Model) -> str | None:
        return self.link(obj) if self.link else None


@dataclass(frozen=True, kw_only=True)
class ListFilter:
    """A ``<select>`` above the table that narrows the queryset.

    ``choices`` returns ``(value, label)`` pairs and may query the database;
    the list view calls ``options()`` once per request and passes the result to
    ``apply()``. ``lookup`` is the queryset filter keyword the chosen value is
    passed to. Values that are not among the options are ignored.
    """

    param: str
    label: Label
    lookup: str
    choices: Callable[[], Iterable[tuple[Any, Label]]]

    def options(self) -> list[Option]:
        return [(str(value), label) for value, label in self.choices()]

    def apply(self, queryset: QuerySet, raw_value: str | None, options: list[Option]) -> QuerySet:
        if raw_value and any(raw_value == value for value, _ in options):
            return queryset.filter(**{self.lookup: raw_value})
        return queryset


@dataclass(frozen=True, kw_only=True)
class RowAction:
    """A per-row link (``method="get"``) or POST button (``method="post"``).

    ``visible`` decides per row and user whether the action is shown; POST
    actions may ask for confirmation first. ``requires_write`` actions are
    shown only to users who hold one of the screen's ``write_roles`` (their
    views refuse everyone else anyway).
    """

    label: Label
    url_name: str
    method: Literal["get", "post"] = "get"
    style: str = "btn"
    confirm: Label | None = None
    requires_write: bool = True
    visible: Callable[[Model, AbstractBaseUser], bool] = _always

    def url(self, obj: Model) -> str:
        return reverse(self.url_name, args=[obj.pk])
