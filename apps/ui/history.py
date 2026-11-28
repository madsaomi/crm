"""Readable change history ("who, when, field: old → new") for any audited record.

Model-agnostic: works for every model with a django-simple-history ``history``
(all ``AuditedModel`` subclasses). Feed it the record and any child rows whose
changes belong on the same card (a student's contacts, its comments)::

    entries = history_entries(student, *student_contacts, *student_comments)

and render the result with ``components/history.html``. Versions are loaded
with one query per model, however many records are passed.

Which fields appear: concrete, editable fields except the bookkeeping ones
(timestamps, archive markers; archiving is reported as its own action).
A model tunes this with two optional class attributes:

* ``history_hidden_fields = ("student",)`` hides more fields, e.g. the parent
  link of a child row that is always shown on the parent's card;
* ``history_formatters = {"phone": format_phone}`` shows a field's stored
  value the way the screens do.
"""

from __future__ import annotations

import datetime
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from django.db import models
from django.utils import formats, timezone
from django.utils.text import capfirst
from django.utils.translation import gettext as _
from django.utils.translation import pgettext

BOOKKEEPING_FIELDS = frozenset({"created_at", "updated_at", "archived_at", "archived_by"})
EMPTY = "—"


class Action(StrEnum):
    CREATED = "created"
    CHANGED = "changed"
    ARCHIVED = "archived"
    RESTORED = "restored"
    DELETED = "deleted"

    @property
    def label(self) -> str:
        return {
            Action.CREATED: pgettext("history action", "Created"),
            Action.CHANGED: pgettext("history action", "Changed"),
            Action.ARCHIVED: pgettext("history action", "Archived"),
            Action.RESTORED: pgettext("history action", "Restored"),
            Action.DELETED: pgettext("history action", "Deleted"),
        }[self]


@dataclass(frozen=True)
class FieldChange:
    label: str
    old: str
    new: str


@dataclass(frozen=True)
class HistoryEntry:
    at: datetime.datetime
    actor: Any  # the user who made the change, or None (system / unknown)
    action: Action
    subject: str  # what changed: "Contact · Mother: 93 485 60 80"
    changes: tuple[FieldChange, ...]

    @property
    def action_label(self) -> str:
        return self.action.label

    @property
    def is_creation(self) -> bool:
        """Creation lists the initial values only (there is no "old")."""
        return self.action is Action.CREATED


def history_entries(*records: models.Model) -> list[HistoryEntry]:
    """Every recorded change of ``records``, newest first."""
    by_model: dict[type[models.Model], list[Any]] = defaultdict(list)
    for record in records:
        by_model[type(record)].append(record.pk)
    formatter = _ValueFormatter()
    entries = [
        entry for model, pks in by_model.items() for entry in _model_entries(model, pks, formatter)
    ]
    # Each record's versions come oldest first; a stable sort then a reversal
    # keeps versions saved within the same clock tick in the right order.
    entries.sort(key=lambda entry: entry.at)
    entries.reverse()
    return entries


def shown_fields(model: type[models.Model]) -> list[models.Field]:
    hidden = BOOKKEEPING_FIELDS | set(getattr(model, "history_hidden_fields", ()))
    return [
        field
        for field in model._meta.concrete_fields
        if field.editable and not field.primary_key and field.name not in hidden
    ]


def _model_entries(
    model: type[models.Model], pks: Sequence[Any], formatter: _ValueFormatter
) -> Iterator[HistoryEntry]:
    """All versions of ``model`` rows ``pks`` in one query, walked per row."""
    pk_name = model._meta.pk.attname
    versions = (
        model.history.filter(**{f"{pk_name}__in": pks})
        .select_related("history_user")
        .order_by(pk_name, "history_date", "history_id")
    )
    fields = shown_fields(model)
    custom = getattr(model, "history_formatters", {})
    subject_kind = capfirst(model._meta.verbose_name)
    previous = None
    for version in versions:
        if previous is not None and getattr(previous, pk_name) != getattr(version, pk_name):
            previous = None  # the next row's history starts
        tracked = [f for f in fields if hasattr(version, f.attname)]
        action, changes = _describe(version, previous, tracked, formatter, custom)
        previous = version
        if action is None:
            continue
        yield HistoryEntry(
            at=version.history_date,
            actor=version.history_user,
            action=action,
            subject=f"{subject_kind} · {version.instance}",
            changes=tuple(changes),
        )


def _describe(
    version,
    previous,
    fields: Iterable[models.Field],
    formatter: _ValueFormatter,
    custom: dict[str, Callable[[Any], str]],
) -> tuple[Action | None, list[FieldChange]]:
    def show(field: models.Field, value: Any) -> str:
        return formatter(field, value, custom.get(field.name))

    if version.history_type == "-":
        return Action.DELETED, []
    if version.history_type == "+" or previous is None:
        changes = [
            FieldChange(capfirst(field.verbose_name), EMPTY, show(field, new))
            for field in fields
            if not _is_empty(new := getattr(version, field.attname))
        ]
        return Action.CREATED, changes

    changes = [
        FieldChange(capfirst(field.verbose_name), show(field, old), show(field, new))
        for field in fields
        if (old := getattr(previous, field.attname)) != (new := getattr(version, field.attname))
    ]
    # Models without archiving simply never report these two actions.
    was_archived = getattr(previous, "archived_at", None) is not None
    is_archived = getattr(version, "archived_at", None) is not None
    if is_archived and not was_archived:
        return Action.ARCHIVED, changes
    if was_archived and not is_archived:
        return Action.RESTORED, changes
    if not changes:
        return None, []  # a save that touched only bookkeeping fields
    return Action.CHANGED, changes


def _is_empty(value: Any) -> bool:
    return value is None or value == ""


class _ValueFormatter:
    """Turns stored values into what a person reads; caches related-row lookups."""

    def __init__(self) -> None:
        self._related: dict[tuple[type[models.Model], Any], str] = {}

    def __call__(
        self, field: models.Field, value: Any, custom: Callable[[Any], str] | None = None
    ) -> str:
        if _is_empty(value):
            return EMPTY
        if custom is not None:
            return custom(value)
        if field.is_relation and field.many_to_one:
            return self._related_label(field.related_model, value)
        if field.choices:
            return str(dict(field.flatchoices).get(value, value))
        if isinstance(field, models.BooleanField):
            return _("Yes") if value else _("No")
        if isinstance(value, datetime.datetime):
            return formats.localize(timezone.localtime(value))
        if isinstance(value, datetime.date):
            return formats.localize(value)
        return str(value)

    def _related_label(self, model: type[models.Model], pk: Any) -> str:
        key = (model, pk)
        if key not in self._related:
            # The base manager reaches archived rows too (see AuditedModel).
            related = model._base_manager.filter(pk=pk).first()
            self._related[key] = str(related) if related is not None else f"#{pk}"
        return self._related[key]
