from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils import timezone

from apps.ui.home import panels_for, stats_for


@login_required
def home(request: HttpRequest) -> HttpResponse:
    """Each role's start page: key numbers (stats) and panels other apps register
    (``apps.ui.home``) — the teacher's lessons today, the supporter's catch-ups,
    the manager's groups."""
    user = request.user
    today = timezone.localdate()
    context = {
        "section_key": "home",
        "today": today,
        "home_stats": stats_for(user, today),
        "home_panels": panels_for(user, today, request),
    }
    return render(request, "dashboard/home.html", context)
