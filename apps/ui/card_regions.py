"""Regions other apps add to a record card, registered from ``AppConfig.ready()``.

A card shows data of apps its own app must not import: the student card
lists the student's groups, but the groups app depends on the students app,
not the reverse. The app that owns the data registers a region for the
card's model; ``ArchivableDetailView`` renders every region registered for
its record's model, in ``order``, after the card's own main column, and adds
the region's records to the card's history::

    register_card_region(
        CardRegion(key="groups", model=Student, template_name="...", build=build_fn)
    )

``build(record, user)`` returns ``RegionContent`` (the template's ``region``
variable, the records whose changes belong on the card, and the fields of
those records this user may not see in the history), or ``None`` to leave
the region out for this user. The card withholds a region's fields from its
whole history, so a field hidden by any region is hidden everywhere on it.
``apps.ui`` itself knows no region.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from django.db.models import Model


@dataclass(frozen=True)
class RegionContent:
    context: Mapping[str, Any]
    history_records: Sequence[Model] = field(default_factory=tuple)
    withheld_fields: Mapping[type[Model], Collection[str]] = field(default_factory=dict)


@dataclass(frozen=True, kw_only=True)
class CardRegion:
    key: str
    model: type[Model]
    template_name: str
    build: Callable[[Model, Any], RegionContent | None]
    order: int = 100
    fragment_id: str = ""
    full_width: bool = False


@dataclass(frozen=True)
class RenderedRegion:
    template_name: str
    content: RegionContent
    fragment_id: str = ""
    full_width: bool = False


_registry: dict[tuple[type[Model], str], CardRegion] = {}


def register_card_region(region: CardRegion) -> None:
    """Add or replace (by model and ``key``) a card region; safe to call more than once."""
    _registry[(region.model, region.key)] = region


def card_regions_for(
    record: Model, user, *, fragment_id: str | None = None
) -> list[RenderedRegion]:
    """The regions registered for ``record``'s model that ``user`` gets, in order."""
    regions = sorted(
        (region for (model, _key), region in _registry.items() if model is type(record)),
        key=lambda region: (region.order, region.key),
    )
    rendered = []
    for region in regions:
        if fragment_id is not None and region.fragment_id != fragment_id:
            continue
        content = region.build(record, user)
        if content is not None:
            rendered.append(
                RenderedRegion(
                    region.template_name, content, region.fragment_id, region.full_width
                )
            )
    return rendered
