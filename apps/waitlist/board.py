"""The applications board (task 21): one column per stage, cards moved by drag
and drop or from each card's «⋯» menu.

* ``ApplicationBoardView`` — the board; the list and the board are two tabs of
  the same section (``waitlist/tabs.html``). Filters: direction and branch.
  Closed applications (enrolled, declined) show only for the last
  ``CLOSED_DAYS`` days, so the board stays a working view.
* ``ApplicationStatusView`` — the move as a form: a refusal or a postponement
  asks for the reason (and the date to call back); simple moves just confirm.
* ``ApplicationMoveView`` — the drop target (htmx POST from
  ``static/js/board.js``): moves at once, or sends to the form when a reason
  is needed.
"""

from __future__ import annotations

import datetime
from typing import Any

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q, QuerySet
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views import View
from django.views.generic import TemplateView

from apps.catalog.choices import branch_choices, direction_choices
from apps.core.versions import VERSION_FIELD, EditVersion, record_version
from apps.ui.forms import StyledFormMixin
from apps.ui.views import ReadRequiredMixin, WriteRequiredMixin, WriteUpdateView, safe_next_url

from . import realtime, services
from .models import ACTIVE_STATUSES, Application, ApplicationStatus
from .views import ApplicationSection

CLOSED_DAYS = 30
COLUMNS = (
    ApplicationStatus.NEW,
    ApplicationStatus.TESTED,
    ApplicationStatus.WAITING,
    ApplicationStatus.POSTPONED,
    ApplicationStatus.DECLINED,
    ApplicationStatus.ENROLLED,
)
CLOSED = (ApplicationStatus.DECLINED, ApplicationStatus.ENROLLED)


def board_url() -> str:
    return reverse("waitlist:application_board")


def status_form_url(application: Application, status: str, next_url: str | None = None) -> str:
    query = {"to": status}
    if next_url:
        query["next"] = next_url
    return f"{reverse('waitlist:application_status', args=[application.pk])}?{urlencode(query)}"


class ApplicationBoardView(ApplicationSection, ReadRequiredMixin, TemplateView):
    template_name = "waitlist/board.html"
    nav_key = "board"
    live_fragments = {"application-board": "waitlist/board_columns.html"}

    def _chosen(self, param: str, options) -> str:
        value = self.request.GET.get(param, "")
        return value if value in {str(pk) for pk, _ in options} else ""

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        user = self.request.user
        directions = list(direction_choices(user))
        branches = list(branch_choices(user))
        direction = self._chosen("direction", directions)
        branch = self._chosen("branch", branches)
        since = timezone.now() - datetime.timedelta(days=CLOSED_DAYS)
        applications: QuerySet = Application.objects.filter(
            Q(status__in=(*ACTIVE_STATUSES, ApplicationStatus.POSTPONED))
            | Q(status__in=CLOSED, updated_at__gte=since)
        )
        if direction:
            applications = applications.filter(direction_id=direction)
        if branch:
            applications = applications.filter(branch_id=branch)
        applications = (
            applications.select_related("student", "direction", "level", "branch")
            .prefetch_related("scores")
            .order_by("-updated_at", "pk")
        )
        can_move = self.can_write(user)
        here = self.request.get_full_path()
        today = timezone.localdate()
        by_status: dict[str, list[dict[str, Any]]] = {status: [] for status in COLUMNS}
        for application in applications:
            movable = can_move and application.status != ApplicationStatus.ENROLLED
            age_days = max(0, (today - timezone.localdate(application.created_at)).days)
            by_status[application.status].append(
                {
                    "application": application,
                    "age_days": age_days,
                    "version": record_version(application),
                    "overdue_call": application.status == ApplicationStatus.POSTPONED
                    and application.contact_after is not None
                    and application.contact_after <= today,
                    "moves": [
                        (status.label, status_form_url(application, status, here))
                        for status in services.BOARD_STATUSES
                        if movable and status != application.status
                    ],
                    "move_url": reverse("waitlist:application_move", args=[application.pk])
                    if movable
                    else "",
                }
            )
        context.update(
            page_title=_("Applications"),
            columns=[
                {
                    "status": status,
                    "label": status.label,
                    "cards": by_status[status],
                    "accepts": can_move and status in services.BOARD_STATUSES,
                    "closed": status in CLOSED,
                }
                for status in COLUMNS
            ],
            closed_days=CLOSED_DAYS,
            can_move=can_move,
            direction_options=directions,
            branch_options=branches,
            selected_direction=direction,
            selected_branch=branch,
            is_filtered=bool(direction or branch),
            create_url=reverse("waitlist:application_create") if can_move else "",
            realtime_list_topic=realtime.LIST_TOPIC,
        )
        return context


class StatusForm(StyledFormMixin, forms.ModelForm):
    status = forms.ChoiceField(
        choices=[(s.value, s.label) for s in services.BOARD_STATUSES], widget=forms.HiddenInput
    )
    status_reason = forms.CharField(
        label=gettext_lazy("Reason"), required=False, widget=forms.Textarea(attrs={"rows": 3})
    )
    contact_after = forms.DateField(
        label=gettext_lazy("Contact after"),
        required=False,
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )

    class Meta:
        model = Application
        fields = ("status", "status_reason", "contact_after")

    def __init__(self, *args, target: str, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial["status"] = target
        if target not in services.NEEDS_REASON:
            del self.fields["status_reason"]
        if target != ApplicationStatus.POSTPONED:
            del self.fields["contact_after"]


class ApplicationStatusView(ApplicationSection, WriteUpdateView):
    form_class = StatusForm

    @property
    def target(self) -> str:
        value = self.request.POST.get("status") or self.request.GET.get("to", "")
        return value if value in services.BOARD_STATUSES else ApplicationStatus.WAITING

    def get_form_kwargs(self) -> dict[str, Any]:
        return {**super().get_form_kwargs(), "target": self.target}

    def check_version(self, form) -> None:
        pass  # change_status compares the version under its lock

    def save_forms(self, form) -> Application:
        data = form.cleaned_data
        return services.change_status(
            self.object,
            status=data["status"],
            by=self.request.user,
            reason=data.get("status_reason", ""),
            contact_after=data.get("contact_after"),
            version=EditVersion.from_form(form),
        )

    def get_cancel_url(self) -> str:
        return safe_next_url(self.request, self.request.GET.get("next")) or board_url()

    def get_success_url(self) -> str:
        return self.get_cancel_url()

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context.update(
            page_title=_("Move “%(application)s” to «%(status)s»")
            % {"application": self.object, "status": ApplicationStatus(self.target).label},
            submit_label=_("Move"),
        )
        return context


class ApplicationMoveView(ApplicationSection, WriteRequiredMixin, View):
    """The drop target. 204 on a done move (the board refreshes itself);
    ``HX-Redirect`` to the form when a reason is needed; 400 with the message
    when the move is refused."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        application = get_object_or_404(Application.objects.all(), pk=pk)
        status = request.POST.get("status", "")
        if status in services.NEEDS_REASON:
            response = HttpResponse(status=204)
            response["HX-Redirect"] = status_form_url(application, status, board_url())
            return response
        try:
            services.change_status(
                application,
                status=status,
                by=request.user,
                version=EditVersion(request.POST.get(VERSION_FIELD, "")),
            )
        except ValidationError as error:
            response = HttpResponse(" ".join(error.messages), status=400)
            response["HX-Reswap"] = "none"
            return response
        return HttpResponse(status=204)
