"""The quick search endpoint (Ctrl+K): ``/search/?q=…`` returns the results
fragment the search dialog in ``base.html`` swaps in (htmx)."""

from __future__ import annotations

from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.views import View

from .navigation import header_links_for
from .search import MIN_TERM_LENGTH, clean_term, search_all

MAX_MENU_HITS = 5


class QuickSearchView(LoginRequiredMixin, View):
    """Menu items whose name has every word, then the providers' hits."""

    def get(self, request: HttpRequest) -> HttpResponse:
        term = clean_term(request.GET.get("q", ""))
        words = term.lower().split()
        menu_links = (
            [
                link
                for link in header_links_for(request.user)
                if all(word in str(link.label).lower() for word in words)
            ][:MAX_MENU_HITS]
            if words
            else []
        )
        response = render(
            request,
            "ui/search_results.html",
            {
                "term": term,
                "too_short": 0 < len(term) < MIN_TERM_LENGTH,
                "menu_links": menu_links,
                "groups": search_all(request.user, term),
            },
        )
        response["Cache-Control"] = "private, no-store"
        return response
