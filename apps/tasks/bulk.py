"""Create tasks from the same filtered, role-scoped rows shown in a source list."""

from copy import copy
from dataclasses import dataclass
from functools import partial
from urllib.parse import urlsplit

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, HttpResponseRedirect, QueryDict
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from apps.accounts.access import role_required
from apps.accounts.roles import can_act_as
from apps.billing.views import DebtorListView
from apps.catchups.views import QueueView
from apps.students.views import StudentListView
from apps.ui.bulk import parse_selected_ids, register_bulk_actions
from apps.ui.forms import add_validation_error
from apps.ui.listing import BulkAction, Label
from apps.ui.modal import is_modal
from apps.ui.views import safe_next_url
from apps.waitlist.views import ApplicationListView

from .forms import TaskFieldsForm
from .policy import TASK_ROLES
from .services import create_tasks_for

MAX_SELECTED_ROWS = 200


@dataclass(frozen=True)
class TaskSource:
    list_name: str
    view_class: type
    title: Label = ""


SOURCES = {
    "students": TaskSource("students:student_list", StudentListView),
    "debtors": TaskSource(
        "billing:debtor_list", DebtorListView, gettext_lazy("Remind about payment")
    ),
    "applications": TaskSource(
        "waitlist:application_list", ApplicationListView, gettext_lazy("Call back")
    ),
    "absences": TaskSource("catchups:queue", QueueView),
}


def _actions(source_key, user):
    source = SOURCES[source_key]
    if not can_act_as(user, *TASK_ROLES) or not source.view_class().can_read(user):
        return ()
    return (
        BulkAction(
            label=_("Assign tasks"),
            url=reverse("tasks:bulk_create", args=[source_key]),
            modal=True,
        ),
    )


def register():
    for source_key, source in SOURCES.items():
        register_bulk_actions(source.list_name, partial(_actions, source_key))


def _source_view(request, source):
    list_url = reverse(source.list_name)
    next_url = safe_next_url(request, request.GET.get("next"))
    parsed = urlsplit(next_url) if next_url else None
    query = parsed.query if parsed and parsed.path == list_url else ""
    list_request = copy(request)
    list_request.GET = QueryDict(query)
    view = source.view_class()
    view.setup(list_request)
    if not view.can_read(request.user):
        raise PermissionDenied
    return view, f"{list_url}?{query}" if query else list_url


def _records(view, ids):
    queryset = view.get_queryset().filter(pk__in=ids).prefetch_related(None)
    if isinstance(view, ApplicationListView):
        return list(queryset.select_related("level__direction"))
    if isinstance(view, QueueView):
        return [absence.enrollment.student for absence in queryset]
    return list(queryset)


def _selection_error(request, context, error, *, status):
    response = render(
        request, "tasks/bulk_selection_error.html", {**context, "error": error}, status=status
    )
    if status == 400:
        response["HX-Reswap"] = "none"
    return response


@never_cache
@role_required(*TASK_ROLES)
@require_http_methods(["GET", "POST"])
def bulk_create(request, source_key):
    source = SOURCES.get(source_key)
    if source is None:
        raise Http404
    view, back = _source_view(request, source)
    context = {
        "page_title": _("Assign tasks"),
        "section_key": view.section_key,
        "section_tabs": view.section_tabs,
        "nav_key": view.nav_key,
        "cancel_url": back,
        "list_url": back,
    }
    ids = parse_selected_ids(request.GET.get("ids", ""), limit=MAX_SELECTED_ROWS)
    if ids is None:
        return _selection_error(
            request,
            context,
            _("Select between 1 and %(limit)d valid rows.") % {"limit": MAX_SELECTED_ROWS},
            status=400,
        )
    records = _records(view, ids)
    if not records:
        return _selection_error(
            request,
            context,
            _("None of the selected rows are available."),
            status=200 if is_modal(request) else 400,
        )

    count = len(records)
    if source_key == "applications":
        title = ngettext("Task for %(count)d application", "Task for %(count)d applications", count)
    else:
        title = ngettext("Task for %(count)d student", "Task for %(count)d students", count)
    form = TaskFieldsForm(
        request.POST if request.method == "POST" else None,
        user=request.user,
        initial={
            "title": source.title,
            "assignee": request.user.pk,
            "due_date": timezone.localdate(),
        },
    )
    if request.method == "POST" and form.is_valid():
        try:
            created = create_tasks_for(
                records, template_task_fields=form.cleaned_data, by=request.user
            )
        except ValidationError as error:
            add_validation_error(form, error)
        else:
            messages.success(request, _("Tasks created: %(count)d") % {"count": created})
            return HttpResponseRedirect(back)
    return render(
        request,
        "tasks/bulk_form.html",
        {**context, "form": form, "page_title": title % {"count": count}, "records": records},
    )
