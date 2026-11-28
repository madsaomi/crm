from __future__ import annotations

from django.http import HttpRequest

from .navigation import header_links_for


def header_links(request: HttpRequest) -> dict[str, object]:
    """``header_links``: the section links shown in the page header for this user."""
    return {"header_links": header_links_for(request.user)}
