"""Catch-up screens (SPEC §5.7): the queue of absences, assigning a catch-up,
the catch-up list, marking the result, cancelling, archiving and restoring.

Every screen shares ``CatchUpSection``: administrators, managers and
supporters open them (``policy.READ_ROLES``); a teacher gets a 403 on every
one, an anonymous visitor the sign-in page. Creating, marking and cancelling
are for administrators and supporters (``WRITE_ROLES``, ASSUMPTION(Q-20) — a
manager only reads); restoring an archived catch-up is for administrators.
Changes go through ``services``.
"""

from __future__ import annotations

from functools import cached_property
from typing import Any
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Q, QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views import View
from django.views.generic import FormView, TemplateView

from apps.accounts.models import User
from apps.accounts.roles import Role, user_role
from apps.attendance.models import Attendance
from apps.catalog.choices import branch_choices
from apps.core.versions import VERSION_FIELD, EditVersion
from apps.groups.models import Group
from apps.groups.policy import visible_groups
from apps.students.models import Student
from apps.students.policy import can_see_contacts, visible_students
from apps.students.search import student_search_condition
from apps.ui.bulk import bulk_actions_for
from apps.ui.forms import add_validation_error
from apps.ui.listing import Column, ListFilter
from apps.ui.versions import VersionedFormMixin
from apps.ui.views import (
    ArchivableListView,
    ReadRequiredMixin,
    RestoreRequiredMixin,
    ScreenMixin,
    SectionAccessMixin,
    WriteRequiredMixin,
    redirect_back,
    safe_next_url,
)

from . import links, queue, realtime, services
from .forms import CancelForm, CatchUpForm, CatchUpUpdateForm
from .models import CatchUp, CatchUpStatus
from .policy import READ_ROLES, RESTORE_ROLES, WRITE_ROLES
from .tables import ALL_ACTIONS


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


# --- the queue -----------------------------------------------------------------


def _group_choices(user) -> list[tuple[int, str]]:
    groups = visible_groups(Group.objects.all(), user).select_related("teacher", "level")
    return [(group.pk, str(group)) for group in groups.order_by("start_time", "pk")]


class QueueView(CatchUpSection, ReadRequiredMixin, TemplateView):
    """The absences waiting for a catch-up, as a sheet with a checkbox per row.

    Filters: branch and group (GET parameters). A supporter sees every absence
    (there is no «only mine»); several absences of one student can be checked
    and assigned together.
    """

    template_name = "catchups/queue.html"
    live_fragments = {"catchup-queue": "catchups/queue_fragment.html"}
    list_url_name = "catchups:queue"
    nav_key = "queue"

    def _read_filter(self, param: str, options: list[tuple[int, str]]) -> str | None:
        value = self.request.GET.get(param)
        allowed = {str(pk) for pk, label in options}
        return value if value in allowed else None

    @cached_property
    def branch_options(self):
        return list(branch_choices())

    @cached_property
    def group_options(self):
        return _group_choices(self.request.user)

    @cached_property
    def branch_filter(self):
        return self._read_filter("branch", self.branch_options)

    @cached_property
    def group_filter(self):
        return self._read_filter("group", self.group_options)

    def get_queryset(self):
        return queue.absence_queue(branch=self.branch_filter, group=self.group_filter)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        user = self.request.user
        today = timezone.localdate()
        rows = [
            {
                "mark": mark,
                "student": mark.enrollment.student,
                "group": mark.enrollment.group,
                "lesson": mark.lesson,
                "status": mark.status,
                "days_ago": (today - mark.lesson.effective_date).days,
            }
            for mark in self.get_queryset()
        ]
        can_change = self.can_write(user)
        if can_change:
            self._add_schedule_links(rows)
        context.update(
            page_title=_("Absence queue"),
            rows=rows,
            bulk_actions=bulk_actions_for(self.get_list_url_name(), user),
            can_change=can_change,
            assign_url=links.assign_url(),
            # A student falling behind has no absence row to tick (S10-12):
            # the form opens empty, with no absences, and asks for the reason.
            behind_url=links.create_url(next_url=links.queue_url()),
            reset_url=links.queue_url(),
            branch_options=self.branch_options,
            group_options=self.group_options,
            selected_branch=self.branch_filter or "",
            selected_group=self.group_filter or "",
            is_filtered=bool(self.branch_filter or self.group_filter),
            empty_text=_("No missed lessons are waiting for a catch-up."),
            queue_topic=realtime.QUEUE_TOPIC,
        )
        return context

    def _add_schedule_links(self, rows: list[dict[str, Any]]) -> None:
        """Give each student's first row a link to the form with all their
        shown absences ticked: the queue is ordered by date, so one student's
        rows are scattered and ticking them one by one is slow (ticking two
        students by mistake is refused). Under a filter, «all» means all the
        rows shown; the form lists every absence of the student anyway."""
        by_student: dict[int, list[int]] = {}
        for row in rows:
            by_student.setdefault(row["student"].pk, []).append(row["mark"].pk)
        back = links.queue_url(branch=self.branch_filter, group=self.group_filter)
        seen: set[int] = set()
        for row in rows:
            student_pk = row["student"].pk
            if student_pk in seen:
                continue
            seen.add(student_pk)
            missed = by_student[student_pk]
            row["count"] = len(missed)
            row["schedule_url"] = links.create_url(student_pk, missed=missed, next_url=back)


class AssignView(CatchUpSection, WriteRequiredMixin, View):
    """POST the checked absences (``missed``) of the queue: opens the catch-up
    form pre-filled, provided they are all one student's and still waiting."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest) -> HttpResponse:
        branch = request.POST.get("branch") or None
        group = request.POST.get("group") or None
        back = links.queue_url(branch=branch, group=group)
        pks = [int(pk) for pk in request.POST.getlist("missed") if pk.isdecimal()]
        if not pks:
            messages.error(request, _("Choose at least one missed lesson."))
            return _go_back(request, back)
        marks = list(queue.absence_queue().filter(pk__in=pks).select_related("enrollment__student"))
        if len(marks) != len(pks):
            messages.error(request, _("Some chosen marks are no longer waiting for a catch-up."))
            return _go_back(request, back)
        students = {mark.enrollment.student_id for mark in marks}
        if len(students) != 1:
            messages.error(request, _("Choose missed lessons of one student."))
            return _go_back(request, back)
        student = marks[0].enrollment.student
        return _go_back(request, links.create_url(student.pk, missed=[m.pk for m in marks]))


# --- the list ------------------------------------------------------------------


def _slot(catchup: CatchUp) -> str:
    return f"{catchup.date:%d.%m.%Y} {catchup.start_time:%H:%M}"


def _missed_dates(catchup: CatchUp) -> str:
    dates = [f"{mark.lesson.effective_date:%d.%m}" for mark in catchup.missed.all()]
    return ", ".join(dates) if dates else "—"


def _status_badge(catchup: CatchUp) -> str | None:
    return (
        catchup.get_status_display()
        if catchup.status
        in (
            CatchUpStatus.NO_SHOW,
            CatchUpStatus.CANCELLED,
        )
        else None
    )


def _supporter_choices(user) -> list[tuple[int, str]]:
    supporters = User.objects.filter(role=Role.SUPPORTER).order_by(
        "first_name", "last_name", "username"
    )
    return [(supporter.pk, str(supporter)) for supporter in supporters]


def _period_condition(period: str) -> Q:
    today = timezone.localdate()
    return {
        "today": Q(date=today),
        "upcoming": Q(date__gte=today),
        "past": Q(date__lt=today),
    }[period]


def _period_choices(user) -> list[tuple[str, Any]]:
    return [("upcoming", _("From today on")), ("today", _("Today")), ("past", _("Past"))]


class CatchUpListView(CatchUpSection, ArchivableListView):
    """The catch-ups, newest first; the status filter defaults to «Planned»."""

    nav_key = "list"
    live_fragments = {"live-list": "ui/list_rows.html"}
    select_related = (
        "student",
        "room__branch",
        "supporter",
        "enrollment__group__teacher",
        "enrollment__group__level",
    )
    prefetch_related = ("missed__lesson",)
    create_label = gettext_lazy("Schedule a catch-up")
    filters = (
        ListFilter(
            param="status",
            label=gettext_lazy("Status"),
            lookup="status",
            choices=lambda user: CatchUpStatus.choices,
        ),
        ListFilter(
            param="supporter",
            label=gettext_lazy("Supporter"),
            lookup="supporter",
            choices=_supporter_choices,
        ),
        ListFilter(
            param="period",
            label=gettext_lazy("Date"),
            lookup=_period_condition,
            choices=_period_choices,
        ),
        ListFilter(
            param="branch",
            label=gettext_lazy("Branch"),
            lookup="room__branch",
            choices=branch_choices,
        ),
    )
    columns = (
        Column(label=gettext_lazy("Date and time"), value=_slot, sort="date"),
        Column(label=gettext_lazy("Student"), value="student", link=Student.get_absolute_url),
        Column(label=gettext_lazy("Room"), value="room"),
        Column(label=gettext_lazy("Supporter"), value="supporter", sort="supporter__last_name"),
        Column(label=gettext_lazy("Missed"), value=_missed_dates),
        Column(
            label=gettext_lazy("Status"),
            value=lambda catchup: catchup.get_status_display(),
            sort="status",
            badge=_status_badge,
        ),
    )
    empty_text = gettext_lazy("No catch-ups yet.")

    def get_create_url_name(self) -> str:
        return "catchups:catchup_create"

    def get_row_actions(self) -> tuple:
        return ALL_ACTIONS

    def get_queryset(self) -> QuerySet:
        queryset = super().get_queryset()
        if self.request.GET.get("status") is None:
            queryset = queryset.filter(status=CatchUpStatus.PLANNED)
        return queryset

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        if self.request.GET.get("status") is None:
            context["filters"] = [
                (f, options, CatchUpStatus.PLANNED if f.param == "status" else current)
                for f, options, current in context["filters"]
            ]
        context["page_title"] = _("Catch-ups")
        context["realtime_list_topic"] = realtime.LIST_TOPIC
        return context


# --- forms ----------------------------------------------------------------------


class CatchUpFormView(CatchUpSection, WriteRequiredMixin, FormView):
    """A catch-up form; back to ``?next=`` (a card) or the list."""

    template_name = "catchups/form.html"

    def load(self) -> None:
        """Resolve the record the form is about (404 before it is shown)."""

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        self.load()
        return super().get(request, *args, **kwargs)

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        self.load()
        return super().post(request, *args, **kwargs)

    def get_success_url(self) -> str:
        return _back(self.request, links.list_url())

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["cancel_url"] = self.get_success_url()
        context.setdefault("intro", [])
        return context


class CatchUpCreateView(CatchUpFormView):
    """Schedule a catch-up; the student is found by search (``?q=``) or passed
    in (``?student=``), and the absences are the chosen student's own."""

    form_class = CatchUpForm

    def get(self, request, *args, **kwargs):
        if request.GET.get("student_missed") == "1":
            response = render(
                request, "components/form_field.html", {"field": self.get_form()["missed"]}
            )
            response["Cache-Control"] = "private, no-store"
            return response
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        if "load_missed" in request.POST:
            # The native select can load absences without submitting a catch-up.
            kwargs = self.get_form_kwargs()
            bound = self.form_class(**kwargs)
            kwargs.pop("data")
            kwargs.pop("files")
            kwargs["initial"] = {
                field.name: field.data for field in bound.visible_fields() if field.name != "missed"
            }
            return self.render_to_response(self.get_context_data(form=self.form_class(**kwargs)))
        return super().post(request, *args, **kwargs)

    def get_search_term(self) -> str:
        return self.request.GET.get("q", "").strip()

    def student_choices(self) -> QuerySet:
        students = visible_students(Student.objects.all(), self.request.user)
        term = self.get_search_term()
        if term:
            students = students.filter(
                student_search_condition(term, by_phone=can_see_contacts(self.request.user))
            ).distinct()
        return students.order_by("last_name", "first_name", "pk")

    def selected_student_pk(self) -> int | None:
        data = self.request.POST if self.request.method == "POST" else self.request.GET
        value = data.get("student", "")
        return int(value) if len(value) <= 19 and value.isdecimal() else None

    def absences_for(self, student_pk: int | None) -> QuerySet:
        if student_pk is None:
            return Attendance.objects.none()
        student = self.student_choices().filter(pk=student_pk).first()
        if student is None:
            return Attendance.objects.none()
        return queue.available_absences(student)

    def get_form_kwargs(self) -> dict[str, Any]:
        return {
            **super().get_form_kwargs(),
            "students": self.student_choices(),
            "absences": self.absences_for(self.selected_student_pk()),
            "student_select_url": self.student_select_url(),
        }

    def student_select_url(self) -> str:
        """Fragment URL for refreshing the missed lessons after a selection."""
        params = {"student_missed": "1"}
        search = self.get_search_term()
        if search:
            params["q"] = search
        return self.request.path + "?" + urlencode(params)

    def get_initial(self) -> dict[str, Any]:
        initial = super().get_initial()
        user = self.request.user
        initial["date"] = timezone.localdate()
        if user_role(user) == Role.SUPPORTER:
            initial["supporter"] = user.pk
        student_pk = self.request.GET.get("student")
        if student_pk and student_pk.isdecimal():
            initial["student"] = student_pk
        missed = self.request.GET.get("missed", "")
        if missed:
            initial["missed"] = [pk for pk in missed.split(",") if pk.isdecimal()]
        return initial

    def form_valid(self, form: CatchUpForm) -> HttpResponse:
        data = form.cleaned_data
        try:
            services.create_catchup(
                data["student"],
                missed=list(data["missed"]),
                date=data["date"],
                start_time=data["start_time"],
                duration_minutes=data["duration_minutes"],
                room=data["room"],
                supporter=data["supporter"],
                reason=data["reason"],
                note=data["note"],
                by=self.request.user,
            )
        except ValidationError as error:
            add_validation_error(form, error)
            return self.form_invalid(form)
        messages.success(self.request, _("Catch-up scheduled."))
        return HttpResponseRedirect(self.get_success_url())

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        next_url = self.request.GET.get("next")
        reset_url = self.request.path
        if next_url:
            reset_url += "?" + urlencode({"next": next_url})
        search = self.get_search_term()
        context.update(
            page_title=_("Schedule a catch-up"),
            search=search,
            next=next_url,
            reset_url=reset_url,
            student_select_url=self.student_select_url(),
            has_matches=bool(search) and context["form"].fields["student"].queryset.exists(),
        )
        return context


class CatchUpUpdateView(VersionedFormMixin, CatchUpFormView):
    """Edit a planned catch-up: only its slot (date, time, room, supporter)
    may move; the student and the missed marks stay as they are. Other statuses
    are refused by the service."""

    form_class = CatchUpUpdateForm

    @cached_property
    def catchup(self) -> CatchUp:
        manager = CatchUp.objects
        if self.request.method == "POST" and self.request.POST.get(VERSION_FIELD):
            manager = CatchUp.all_objects
        return get_object_or_404(manager.select_related("student"), pk=self.kwargs["pk"])

    def get_edit_record(self, form) -> CatchUp:
        return self.catchup

    def load(self) -> CatchUp:
        return self.catchup

    def get_form_kwargs(self) -> dict[str, Any]:
        return {**super().get_form_kwargs(), "instance": self.catchup}

    def form_valid(self, form: CatchUpUpdateForm) -> HttpResponse:
        data = form.cleaned_data
        try:
            services.update_catchup(
                self.catchup,
                date=data["date"],
                start_time=data["start_time"],
                duration_minutes=data["duration_minutes"],
                room=data["room"],
                supporter=data["supporter"],
                reason=data["reason"],
                note=data["note"],
                by=self.request.user,
                version=EditVersion.from_form(form),
            )
        except ValidationError as error:
            add_validation_error(form, error)
            return self.form_invalid(form)
        messages.success(self.request, _("Catch-up updated."))
        return HttpResponseRedirect(self.get_success_url())

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        catchup = self.catchup
        context.update(
            page_title=_("Edit catch-up: %(catchup)s") % {"catchup": catchup},
            intro=[str(catchup.student)],
        )
        return context


class CancelCatchUpView(CatchUpFormView):
    """Cancel a catch-up; the reason is required. Its absences are freed."""

    form_class = CancelForm

    @cached_property
    def catchup(self) -> CatchUp:
        return get_object_or_404(CatchUp.objects.select_related("student"), pk=self.kwargs["pk"])

    def load(self) -> CatchUp:
        return self.catchup

    def form_valid(self, form: CancelForm) -> HttpResponse:
        try:
            services.cancel_catchup(
                self.catchup, reason=form.cleaned_data["cancel_reason"], by=self.request.user
            )
        except ValidationError as error:
            add_validation_error(form, error)
            return self.form_invalid(form)
        messages.success(self.request, _("Catch-up cancelled."))
        return HttpResponseRedirect(self.get_success_url())

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        catchup = self.catchup
        context.update(
            page_title=_("Cancel catch-up: %(catchup)s") % {"catchup": catchup},
            intro=[str(catchup.student)],
            submit_label=_("Cancel the catch-up"),
            submit_style="btn-danger",
            cancel_label=_("Back"),
        )
        return context


# --- result marking, archiving, restoring --------------------------------------


class MarkResultView(CatchUpSection, WriteRequiredMixin, View):
    """POST: record the result of a planned catch-up (done / no-show)."""

    http_method_names = ["post"]
    status: str

    @cached_property
    def catchup(self) -> CatchUp:
        return get_object_or_404(CatchUp.all_objects.all(), pk=self.kwargs["pk"])

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        try:
            services.mark_catchup(
                self.catchup,
                status=self.status,
                by=request.user,
                version=EditVersion(request.POST.get(VERSION_FIELD, "")),
            )
        except ValidationError as error:
            for message in error.messages:
                messages.error(request, message)
        else:
            messages.success(request, self.success_message())
        return _go_back(request, _back(request, links.list_url()))

    def success_message(self) -> str:
        raise NotImplementedError


class MarkDoneView(MarkResultView):
    status = CatchUpStatus.DONE

    def success_message(self) -> str:
        return _("Catch-up marked as done.")


class MarkNoShowView(MarkResultView):
    status = CatchUpStatus.NO_SHOW

    def success_message(self) -> str:
        return _("Catch-up marked as not attended.")


class CatchUpArchiveView(CatchUpSection, WriteRequiredMixin, View):
    """Archive a catch-up entered by mistake (no reason: «Cancel» is the one
    with a reason)."""

    http_method_names = ["post"]

    @cached_property
    def catchup(self) -> CatchUp:
        return get_object_or_404(CatchUp.all_objects.all(), pk=self.kwargs["pk"])

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        if services.archive_catchup(self.catchup, by=request.user):
            messages.success(request, _("Catch-up moved to the archive."))
        return _go_back(request, _back(request, links.list_url()))


class CatchUpRestoreView(CatchUpSection, RestoreRequiredMixin, View):
    """Bring an archived catch-up back (administrators, SPEC §6.1)."""

    http_method_names = ["post"]

    @cached_property
    def catchup(self) -> CatchUp:
        return get_object_or_404(CatchUp.all_objects.all(), pk=self.kwargs["pk"])

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        try:
            restored = services.restore_catchup(self.catchup, by=request.user)
        except ValidationError as error:
            for message in error.messages:
                messages.error(request, message)
        else:
            if restored:
                messages.success(request, _("Catch-up restored."))
        return _go_back(request, _back(request, links.list_url()))
