from __future__ import annotations

from django.http import HttpRequest

from .navigation import nav_sections_for


def header_links(request: HttpRequest) -> dict[str, object]:
    """``nav_sections``: the app menu (left sidebar) for this user, by group."""
    return {"nav_sections": nav_sections_for(request.user)}
