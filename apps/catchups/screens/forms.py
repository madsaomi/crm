"""Catch-up forms: schedule, edit, cancel."""

from __future__ import annotations

from functools import cached_property
from typing import Any
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.generic import FormView

from apps.accounts.roles import Role, user_role
from apps.attendance.models import Attendance
from apps.core.versions import VERSION_FIELD, EditVersion
from apps.students.models import Student
from apps.students.search import scoped_student_search
from apps.ui.forms import add_validation_error
from apps.ui.versions import VersionedFormMixin
from apps.ui.views import WriteRequiredMixin

from .. import links, queue, services
from ..forms import CancelForm, CatchUpForm, CatchUpUpdateForm
from ..models import CatchUp
from .base import CatchUpSection, _back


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
        return scoped_student_search(
            Student.objects.all(), self.request.user, self.get_search_term()
        )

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
