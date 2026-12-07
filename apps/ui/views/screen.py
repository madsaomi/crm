"""The screen base: menu position, URL names, live fragments and redirects."""

from __future__ import annotations

from typing import Any

from django.core.exceptions import ImproperlyConfigured
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import reverse
from django.utils.cache import patch_vary_headers
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.text import capfirst

from ..routing import screen_url_name


def list_total(headers, label_of_column, *, label, value, style="") -> dict[str, Any]:
    """The total row under one column of a list (templates/ui/total_footer.html).

    ``label_of_column`` names the column the value stands under; the label
    fills the columns before it, an empty cell the ones after.
    """
    index = next(i for i, header in enumerate(headers) if header["label"] == label_of_column)
    return {
        "label": label,
        "value": value,
        "style": style,
        "before": index,
        "after": len(headers) - index - 1,
    }


class ScreenMixin:
    """What every screen of a section shares: menu position, tabs, URL names.

    Each section defines one subclass (e.g. ``StudentSection``) that all its
    views inherit. ``section_key`` and ``nav_key`` mark the current link of the
    app menu (see ``apps.ui.navigation``); ``section_tabs`` (optional) names a
    template of tabs shown above the page (reference data).
    ``url_prefix = "namespace:name"`` names the section's screens
    (``<prefix>_list``, ``<prefix>_update``, ...; see ``apps.ui.routing``); a
    section whose list is named otherwise sets ``list_url_name`` instead.
    """

    section_key: str = ""
    section_tabs: str | None = None
    nav_key: str = ""
    url_prefix: str = ""
    list_url_name: str = ""
    live_fragments: dict[str, str] = {}

    def get_url_prefix(self) -> str:
        if not self.url_prefix:
            raise ImproperlyConfigured(f"{type(self).__name__} must set url_prefix.")
        return self.url_prefix

    def url_name(self, screen: str) -> str:
        return screen_url_name(
            self.get_url_prefix(), screen, owner=f"{type(self).__name__}.url_prefix"
        )

    def get_list_url_name(self) -> str:
        if self.list_url_name:
            return self.list_url_name
        if self.url_prefix:
            return self.url_name("list")
        raise ImproperlyConfigured(f"{type(self).__name__} must set url_prefix or list_url_name.")

    def get_list_url(self) -> str:
        return reverse(self.get_list_url_name())

    def list_crumb(self) -> dict[str, str]:
        """The first step of the breadcrumbs above a card or a form: back to the list."""
        model = getattr(self, "model", None)
        label = capfirst(model._meta.verbose_name_plural) if model is not None else ""
        return {"label": label, "url": self.get_list_url()}

    def live_target(self) -> str | None:
        if (
            self.request.headers.get("HX-Request") == "true"
            and self.request.headers.get("X-CRM-Live") == "1"
        ):
            return self.request.headers.get("HX-Target")
        return None

    def render_to_response(self, context, **response_kwargs):
        target = self.live_target()
        if target:
            name = self.live_fragments.get(target)
            if name is None:
                for region in context.get("card_regions", ()):
                    if region.fragment_id == target:
                        name = region.template_name
                        context["region"] = region.content.context
                        break
            if name is None:
                raise Http404
            response = self.response_class(self.request, name, context, **response_kwargs)
            response["Cache-Control"] = "private, no-store"
        else:
            response = super().render_to_response(context, **response_kwargs)
        if self.live_fragments or self.show_live_regions:
            patch_vary_headers(response, ("HX-Request", "HX-Target", "X-CRM-Live"))
        return response

    show_live_regions = False

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context.update(
            section_key=self.section_key,
            section_tabs=self.section_tabs,
            nav_key=self.nav_key,
            list_url=self.get_list_url(),
        )
        return context


def safe_next_url(request: HttpRequest, next_url: str | None) -> str | None:
    """``next_url`` if it is a page of this site (a ``next`` sent back by a card), else ``None``."""
    if not next_url:
        return None
    is_safe = url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    )
    return next_url if is_safe else None


def redirect_back(request: HttpRequest, url: str, *, keep_query: bool = True) -> HttpResponse:
    """Redirect to ``url``, keeping the current query string unless told not to; HTMX-aware."""
    if keep_query and request.GET:
        url = f"{url}?{request.GET.urlencode()}"
    if request.headers.get("HX-Request") == "true":
        response = HttpResponse()
        response["HX-Redirect"] = url
        return response
    return HttpResponseRedirect(url)
