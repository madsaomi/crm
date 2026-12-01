"""Readable change history ("who, when, field: old → new") for any audited record.

Model-agnostic: works for every model with a django-simple-history ``history``
(all ``AuditedModel`` subclasses). Feed it the record and any child rows whose
changes belong on the same card (a student's contacts, its comments)::

    entries = history_entries(student, *student_contacts, *student_comments)

and render the result with ``components/history.html``.

Query cost is constant in the number of records and versions: one query per
model for its versions, plus one ``in_bulk`` per related model for the labels
of the foreign keys shown (``Room`` labels come with their branch).

Which fields appear: concrete, editable fields except the bookkeeping ones
(timestamps, archive markers; archiving is reported as its own action).
A model tunes this with optional class attributes:

* ``history_hidden_fields = ("student",)`` hides more fields, e.g. the parent
  link of a child row that is always shown on the parent's card;
* ``history_formatters = {"phone": format_phone}`` shows a field's stored
  value the way the screens do; for a foreign key the formatter gets the
  related row (bulk-loaded) instead of its key, so it can name it with less
  than its ``__str__`` (an enrollment by its student and date, without the
  group);
* ``history_subject(version) -> str`` (a classmethod) names the record an
  entry is about. By default it is ``"<Verbose name> · <str(record)>"``; the
  shown foreign keys are attached to the record from the bulk load, so a
  ``__str__`` that reads them is free. A ``__str__`` that follows any other
  relation costs a query per version: keep ``__str__`` of child models
  free of such relations, or define ``history_subject``.
"""

from __future__ import annotations

import datetime
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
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

RelatedRows = dict[type[models.Model], dict[Any, models.Model]]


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


Withheld = Mapping[type[models.Model], Collection[str]]


def field_names(fields: Collection[str]) -> frozenset[str]:
    """``fields`` as a set of names; a bare ``str`` is refused (``"price"``
    would otherwise be read as its letters and hide nothing)."""
    if isinstance(fields, str):
        raise TypeError(
            f"Withheld fields must be a collection of names, not the string {fields!r}."
        )
    return frozenset(fields)


def history_entries(
    *records: models.Model,
    withheld: Withheld | None = None,
) -> list[HistoryEntry]:
    """Every recorded change of ``records``, newest first.

    ``withheld`` names fields this reader may not see, per model
    (``{Group: ("monthly_price",)}`` for a teacher): their changes are left out.
    """
    withheld = {model: field_names(fields) for model, fields in (withheld or {}).items()}
    by_model: dict[type[models.Model], list[Any]] = defaultdict(list)
    for record in records:
        by_model[type(record)].append(record.pk)
    versions = {
        model: _load_versions(model, pks)
        for model, pks in by_model.items()
        # A model whose every shown field is withheld is not the reader's to
        # know at all: its subject ("Contract · LS-101") would leak on its own.
        if not _hidden_entirely(model, withheld.get(model, frozenset()))
    }
    related = _load_related(versions)
    formatter = _ValueFormatter(related)
    entries = [
        entry
        for model, model_versions in versions.items()
        for entry in _model_entries(
            model, model_versions, formatter, related, withheld.get(model, frozenset())
        )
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


def _hidden_entirely(model: type[models.Model], withheld: frozenset[str]) -> bool:
    """Whether ``withheld`` covers every field the history would show: then not
    even the entry's subject may be shown."""
    return bool(withheld) and all(field.name in withheld for field in shown_fields(model))


def _foreign_keys(model: type[models.Model]) -> list[models.Field]:
    return [field for field in shown_fields(model) if field.is_relation and field.many_to_one]


def _load_versions(model: type[models.Model], pks: Sequence[Any]) -> list[Any]:
    """All versions of ``model`` rows ``pks`` in one query, grouped by row, oldest first."""
    pk_name = model._meta.pk.attname
    return list(
        model.history.filter(**{f"{pk_name}__in": pks})
        .select_related("history_user")
        .order_by(pk_name, "history_date", "history_id")
    )


def _load_related(versions: dict[type[models.Model], list[Any]]) -> RelatedRows:
    """The rows the shown foreign keys point at: one ``in_bulk`` per related model."""
    wanted: dict[type[models.Model], set[Any]] = defaultdict(set)
    for model, model_versions in versions.items():
        for field in _foreign_keys(model):
            wanted[field.related_model].update(
                value
                for version in model_versions
                if (value := getattr(version, field.attname, None)) is not None
            )
    # The base manager reaches archived rows too (see AuditedModel);
    # ``select_related()`` brings the related rows' own required parents
    # (a room's branch), which their ``__str__`` usually shows.
    return {
        model: model._base_manager.select_related().in_bulk(pks)
        for model, pks in wanted.items()
        if pks
    }


def _subject(model: type[models.Model], version, related: RelatedRows) -> str:
    custom = getattr(model, "history_subject", None)
    if custom is not None:
        return custom(version)
    instance = version.instance
    for field in _foreign_keys(model):
        row = related.get(field.related_model, {}).get(getattr(instance, field.attname))
        if row is not None:
            field.set_cached_value(instance, row)
    return f"{capfirst(model._meta.verbose_name)} · {instance}"


def _model_entries(
    model: type[models.Model],
    versions: Iterable[Any],
    formatter: _ValueFormatter,
    related: RelatedRows,
    withheld: frozenset[str],
) -> Iterator[HistoryEntry]:
    """Entries for ``model``'s versions, walked row by row."""
    pk_name = model._meta.pk.attname
    fields = [field for field in shown_fields(model) if field.name not in withheld]
    custom = getattr(model, "history_formatters", {})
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
            subject=_subject(model, version, related),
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
    """Turns stored values into what a person reads; related rows come preloaded."""

    def __init__(self, related: RelatedRows) -> None:
        self._related = related

    def __call__(
        self, field: models.Field, value: Any, custom: Callable[[Any], str] | None = None
    ) -> str:
        if _is_empty(value):
            return EMPTY
        if field.is_relation and field.many_to_one:
            row = self._related.get(field.related_model, {}).get(value)
            if row is None:
                return f"#{value}"
            return custom(row) if custom is not None else str(row)
        if custom is not None:
            return custom(value)
        if field.choices:
            return str(dict(field.flatchoices).get(value, value))
        if isinstance(field, models.BooleanField):
            return _("Yes") if value else _("No")
        if isinstance(value, datetime.datetime):
            return formats.localize(timezone.localtime(value))
        if isinstance(value, datetime.date):
            return formats.localize(value)
        if isinstance(value, datetime.time):
            return value.strftime("%H:%M")
        return str(value)
