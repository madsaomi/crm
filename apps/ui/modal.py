"""Short forms in a modal window (task 25).

A link marked ``data-modal`` (``static/js/modal.js``) loads its page with the
``X-CRM-Modal: 1`` header into the ``<dialog>`` of ``base.html``. Any form
page built on ``ui/form.html`` then renders without the app frame
(``ui/modal_frame.html``) and posts back into the dialog with htmx:

* invalid input — the form comes back with its errors, still in the dialog;
* saved — the view redirects as usual; ``ModalRedirectMiddleware`` turns that
  redirect into ``HX-Redirect`` so the browser goes to the page the view chose
  (the card the form was opened from, with its flash message).

Without JavaScript the same link opens the full page, as before.
"""

from __future__ import annotations

from collections.abc import Callable

from django.http import HttpRequest, HttpResponse
from django.utils.cache import patch_vary_headers

MODAL_HEADER = "X-CRM-Modal"
REDIRECT_CODES = (301, 302, 303, 307, 308)


def is_modal(request: HttpRequest) -> bool:
    return request.headers.get(MODAL_HEADER) == "1"


def modal(request: HttpRequest) -> dict[str, object]:
    """Context processor: ``modal`` — the page is being shown in the dialog."""
    return {"modal": is_modal(request)}


class ModalRedirectMiddleware:
    """A redirect answering a modal request becomes ``HX-Redirect`` (htmx would
    otherwise follow it and put the whole next page into the dialog)."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)
        if not is_modal(request):
            return response
        patch_vary_headers(response, (MODAL_HEADER,))
        if response.status_code in REDIRECT_CODES and response.has_header("Location"):
            redirect = HttpResponse(status=200)
            redirect["HX-Redirect"] = response["Location"]
            redirect["Cache-Control"] = "no-store"
            patch_vary_headers(redirect, (MODAL_HEADER,))
            # Keep cookies the view set (the flash message lives in one).
            redirect.cookies = response.cookies
            return redirect
        return response
