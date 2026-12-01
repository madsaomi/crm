"""After a student is enrolled from an application, mark the application
enrolled (SPEC §5.3, §5.5).

The enrollment screen belongs to ``apps.groups``, which must not import the
waitlist. It calls the listeners of ``apps.groups.events``; this one reads the
``application`` the «Enroll» link put in the query string and asks the
waitlist service to update that application.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.http import HttpRequest

from apps.groups.models import Enrollment

from . import services
from .models import Application
from .policy import can_change_waitlist


def mark_application_enrolled(request: HttpRequest, enrollment: Enrollment) -> None:
    """Set the application named by ``?application=`` enrolled with ``enrollment``.

    Only who may change the waiting list can do it. A missing or foreign
    application is ignored (a hand-edited link must not block an enrollment);
    one in the archive, in a final status or about another direction is
    refused by the service, as the card would.
    """
    if not can_change_waitlist(request.user):
        return
    raw = request.GET.get("application", "")
    try:
        application_pk = int(raw)
    except (TypeError, ValueError):
        return
    application = Application.objects.filter(pk=application_pk).first()
    if application is None or application.student_id != enrollment.student_id:
        return
    try:
        services.mark_enrolled(application, enrollment, by=request.user)
    except ValidationError:
        # The enrollment is a fact already; a stale application is not a
        # reason to undo it. The card will show the application as it is.
        return
