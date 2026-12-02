from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.ui.home import panels_for, stats_for

from .my_groups import (
    can_see_my_groups,
    can_toggle_all_groups,
    my_groups_rows,
    wants_all_groups,
)


@login_required
def home(request: HttpRequest) -> HttpResponse:
    """Each role's start page: key numbers (stats) and panels other apps register
    (``apps.ui.home``) — the teacher's lessons today, the supporter's catch-ups —
    then «My groups» for managers and administrators (SPEC §5.4.1)."""
    user = request.user
    today = timezone.localdate()
    context = {
        "section_key": "home",
        "today": today,
        "home_stats": stats_for(user, today),
        "home_panels": panels_for(user, today),
    }
    if can_see_my_groups(user):
        everyone = wants_all_groups(user, request.GET.get("all") == "1")
        context.update(
            my_groups=True,
            rows=my_groups_rows(user, today=today, everyone=everyone),
            everyone=everyone,
            can_toggle=can_toggle_all_groups(user),
            title=_("All groups") if everyone else _("My groups"),
        )
    return render(request, "dashboard/home.html", context)
