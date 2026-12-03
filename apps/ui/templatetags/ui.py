"""Display-only template helpers: inline icons and initials avatars.

``{% load ui %}``, then:

- ``{% icon "users" %}`` — a Tabler outline icon from ``static/icons/`` (copied
  there by ``scripts/copy-vendor.mjs``), inlined so it takes ``currentColor``.
  Decorative: always ``aria-hidden``; a control that shows only an icon needs
  its own ``aria-label``. An optional second argument replaces the size class
  (default ``size-4``).
- ``{{ person|initials }}`` — two letters for an avatar (``Aysulu Karimova`` → ``AK``).
- ``{{ person|tint }}`` — 0–7, a stable pick of the avatar colour for that name.
"""

from __future__ import annotations

import re
import zlib
from functools import lru_cache

from django import template
from django.contrib.staticfiles import finders
from django.utils.html import format_html
from django.utils.safestring import SafeString, mark_safe

from apps.core.versions import VERSION_FIELD, record_version

register = template.Library()

TINT_COUNT = 8  # the .tint-0 … .tint-7 classes in static/src/input.css
_ICON_NAME = re.compile(r"[a-z0-9-]+")


@lru_cache(maxsize=64)
def _icon_svg(name: str) -> str:
    if not _ICON_NAME.fullmatch(name):
        raise ValueError(f"Bad icon name: {name!r}")
    path = finders.find(f"icons/{name}.svg")
    if path is None:
        raise ValueError(f"No icon {name!r}: list it in scripts/copy-vendor.mjs")
    with open(path, encoding="utf-8") as svg:
        return svg.read().strip()


@register.simple_tag
def icon(name: str | None, size: str = "size-4") -> SafeString:
    """The icon ``name`` as inline SVG, or nothing when ``name`` is empty."""
    if not name:
        return mark_safe("")
    svg = _icon_svg(name)
    attributes = format_html(' class="{} shrink-0" aria-hidden="true" focusable="false"', size)
    # The SVG is our own copied file, never user input.
    return mark_safe(svg.replace("<svg", f"<svg{attributes}", 1))


@register.simple_tag
def record_version_input(record) -> SafeString:
    return format_html(
        '<input type="hidden" name="{}" value="{}">', VERSION_FIELD, record_version(record)
    )


@register.filter
def initials(person: object) -> str:
    """Up to two capital letters from a person's name."""
    words = [word for word in re.split(r"[\s._-]+", str(person or "")) if word]
    if not words:
        return "?"
    if len(words) == 1:
        return words[0][:2].upper()
    return (words[0][0] + words[1][0]).upper()


@register.filter
def tint(value: object) -> int:
    """A stable 0–7 for ``value`` (same name, same colour, across processes)."""
    return zlib.crc32(str(value or "").encode("utf-8")) % TINT_COUNT


@register.filter
def fields_with_errors(form) -> list:
    """The visible fields of ``form`` that have errors (the summary above a form)."""
    if not hasattr(form, "visible_fields"):
        return []
    return [field for field in form.visible_fields() if field.errors]
