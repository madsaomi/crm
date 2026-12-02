from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.utils.translation import gettext as _

from .my_groups import (
    can_see_my_groups,
    can_toggle_all_groups,
    my_groups_rows,
    wants_all_groups,
)


@login_required
def home(request: HttpRequest) -> HttpResponse:
    """Managers and administrators get «My groups» (SPEC §5.4.1); other roles the plain page."""
    user = request.user
    if not can_see_my_groups(user):
        return render(request, "dashboard/home.html", {"section_key": "home"})
    everyone = wants_all_groups(user, request.GET.get("all") == "1")
    rows = my_groups_rows(user, today=timezone.localdate(), everyone=everyone)
    return render(
        request,
        "dashboard/home.html",
        {
            "section_key": "home",
            "my_groups": True,
            "rows": rows,
            "everyone": everyone,
            "can_toggle": can_toggle_all_groups(user),
            "title": _("All groups") if everyone else _("My groups"),
        },
    )
