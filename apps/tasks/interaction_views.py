from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.ui.forms import add_validation_error
from apps.waitlist.models import Application

from .interaction_cards import FEED_TEMPLATE, HOSTS, feed_context
from .interaction_forms import InteractionForm
from .models import Interaction
from .policy import can_log_interaction
from .services import archive_interaction, log_interaction


def _host(user, host, pk):
    if not can_log_interaction(user):
        raise PermissionDenied
    if host not in HOSTS:
        raise Http404
    records = HOSTS[host].all_objects.all()
    if host == "application":
        records = records.select_related("student")
    return get_object_or_404(records, pk=pk)


def _respond(request, record, form=None, *, message=""):
    if request.headers.get("HX-Request") == "true":
        region = feed_context(record, request.user, form=form)
        response = render(request, FEED_TEMPLATE, {"region": region})
        if region["in_student_feed"] and form is None:
            response["HX-Trigger-After-Swap"] = "student-timeline-changed"
        return response
    if form is not None:
        errors = (error for field_errors in form.errors.values() for error in field_errors)
        messages.error(request, " ".join(errors))
    elif message:
        messages.success(request, message)
    return redirect(record.get_absolute_url() + "#interaction-feed")


@login_required
@require_POST
def add_interaction(request, host, pk):
    record = _host(request.user, host, pk)
    form = InteractionForm(request.POST)
    if form.is_valid():
        data = form.cleaned_data
        application = record if isinstance(record, Application) else None
        try:
            log_interaction(
                actor=request.user,
                student=application.student if application else record,
                application=application,
                kind=data["kind"],
                direction=data["direction"],
                at=data["at"],
                summary=data["summary"],
                next_step=data["next_step"],
                followup_due_date=data["followup_due_date"] if data["create_task"] else None,
            )
        except ValidationError as exc:
            add_validation_error(form, exc)
        else:
            return _respond(request, record, message=_("Interaction added."))
    return _respond(request, record, form=form)


@login_required
@require_POST
def archive_entry(request, host, pk, entry_pk):
    record = _host(request.user, host, pk)
    entry = get_object_or_404(Interaction.all_objects, pk=entry_pk, **{host: record})
    archive_interaction(entry, by=request.user)
    return _respond(request, record, message=_("Interaction moved to the archive."))


interaction_patterns = [
    path("interactions/<str:host>/<int:pk>/add/", add_interaction, name="interaction_add"),
    path(
        "interactions/<str:host>/<int:pk>/<int:entry_pk>/archive/",
        archive_entry,
        name="interaction_archive",
    ),
]
