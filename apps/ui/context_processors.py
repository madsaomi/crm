from __future__ import annotations

from django.http import HttpRequest

from .navigation import nav_sections_for
from .search import search_texts

NAV_COLLAPSED_COOKIE = "nav_collapsed"


def header_links(request: HttpRequest) -> dict[str, object]:
    """``nav_sections``: the app menu (left sidebar) for this user, by group;
    ``nav_collapsed``: the sidebar is folded to icons (a cookie set by
    ``static/js/nav.js``, read here so the page is drawn folded from the start);
    ``search_placeholder`` / ``search_hint``: the quick search's texts for this
    user (``search.search_texts``)."""
    return {
        "nav_sections": nav_sections_for(request.user),
        "nav_collapsed": request.COOKIES.get(NAV_COLLAPSED_COOKIE) == "1",
        **search_texts(request.user),
    }
