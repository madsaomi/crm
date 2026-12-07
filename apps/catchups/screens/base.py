"""Shared base of the catch-up screens: the section and the back helpers."""

from __future__ import annotations

from django.http import HttpRequest, HttpResponse

from apps.ui.views import ScreenMixin, SectionAccessMixin, redirect_back, safe_next_url

from ..models import CatchUp
from ..policy import READ_ROLES, RESTORE_ROLES, WRITE_ROLES


class CatchUpSection(SectionAccessMixin, ScreenMixin):
    """Shared by every catch-up screen: who opens them and the sidebar."""

    model = CatchUp
    section_key = "catchups"
    list_url_name = "catchups:catchup_list"
    read_roles = READ_ROLES
    write_roles = WRITE_ROLES
    restore_roles = RESTORE_ROLES


def _back(request: HttpRequest, fallback: str) -> str:
    """The posted or linked ``next`` when it is a page of this site, else ``fallback``."""
    return safe_next_url(request, request.POST.get("next") or request.GET.get("next")) or fallback


def _go_back(request: HttpRequest, url: str) -> HttpResponse:
    """Back to ``url``; ``HX-Redirect`` for HTMX (a row action's ``hx-post``)."""
    return redirect_back(request, url, keep_query=False)
