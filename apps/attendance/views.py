"""Attendance screens: a group's sheet (students × lessons of a month),
opening a month, marking a cell, and cancelling / moving / replanning a lesson.

Every screen shares ``AttendanceSection``: any staff role may open it, and
``visible_groups`` is its ``scope_queryset``, so another teacher's group (or
its lesson) is a 404 on every screen, before any other check. Then the
action's own rule decides (``policy``): a 403 for who may read but not do it.
An archived group's sheet opens read-only. Changes go through ``services``.
"""

from __future__ import annotations

import datetime
from functools import cached_property
from typing import Any

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q, QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic import FormView, TemplateView

from apps.accounts.roles import Role
from apps.groups.models import Enrollment, Group
from apps.groups.policy import visible_groups
from apps.students.models import Student
from apps.students.policy import visible_students
from apps.ui.forms import add_validation_error
from apps.ui.views import ReadRequiredMixin, ScreenMixin, SectionAccessMixin, safe_next_url

from . import links, services
from .forms import MarkAttendanceForm, OpenMonthForm, RescheduleLessonForm, SheetMonthForm
from .links import lesson_sheet_url, sheet_url
from .models import Attendance, Lesson, LessonStatus, enrollment_covers
from .policy import LESSON_MANAGER_ROLES, can_manage_lessons, can_mark_attendance, can_see_billing


def _shift_month(first: datetime.date, delta: int) -> datetime.date:
    total = first.year * 12 + (first.month - 1) + delta
    return datetime.date(total // 12, total % 12 + 1, 1)


def _is_htmx(request: HttpRequest) -> bool:
    return request.headers.get("HX-Request") == "true"


class AttendanceSection(SectionAccessMixin, ScreenMixin):
    """Shared by every attendance screen: who opens them and which groups they reach."""

    model = Group
    section_key = "groups"
    list_url_name = "groups:group_list"
    read_roles = (Role.ADMIN, Role.MANAGER, Role.SUPPORTER, Role.TEACHER)
    # Opening a month and changing lessons; marking has its own rule (policy).
    write_roles = LESSON_MANAGER_ROLES

    @classmethod
    def scope_queryset(cls, queryset: QuerySet, user) -> QuerySet:
        return visible_groups(queryset, user)


class AttendanceScreen(AttendanceSection, ReadRequiredMixin):
    """Sign-in and a reading role first; then the group (or lesson) inside the scope."""

    kwargs: dict[str, Any]

    def scoped_group(self, pk: int) -> Group:
        groups = Group.all_objects.select_related("teacher", "level", "direction")
        return get_object_or_404(self.scope_queryset(groups, self.request.user), pk=pk)


# --- the sheet ----------------------------------------------------------------


def _lesson_actions(lesson: Lesson) -> list[dict[str, Any]]:
    """The column menu of ``lesson``: only what ``LESSON_TRANSITIONS`` allows."""
    allowed = lesson.allowed_statuses
    actions = []
    if LessonStatus.RESCHEDULED in allowed:
        actions.append(
            {
                "label": _("Move"),
                "url": reverse("attendance:lesson_reschedule", args=[lesson.pk]),
                "method": "get",
            }
        )
    if LessonStatus.PLANNED in allowed:
        actions.append(
            {
                "label": _("Back to plan"),
                "url": reverse("attendance:lesson_replan", args=[lesson.pk]),
                "method": "post",
            }
        )
    if LessonStatus.CANCELLED in allowed:
        actions.append(
            {
                "label": _("Cancel lesson"),
                "url": reverse("attendance:lesson_cancel", args=[lesson.pk]),
                "method": "post",
                "danger": True,
            }
        )
    return actions


def cell_context(
    *,
    lesson: Lesson,
    enrollment: Enrollment,
    mark: Attendance | None,
    can_mark: bool,
    student_name: str,
) -> dict[str, Any]:
    """What ``_cell.html`` needs for one cell of the sheet."""
    # ASSUMPTION(Q-07): outside the enrollment's dates a cell is off (grey, inactive).
    off = lesson.status == LessonStatus.CANCELLED or not enrollment_covers(
        enrollment, lesson.effective_date
    )
    markable = can_mark and not off
    # ASSUMPTION(Q-11): a mark left outside the dates (a backdated leave or
    # transfer) is not touched automatically, but can still be removed.
    clearable = can_mark and mark is not None
    return {
        "lesson": lesson,
        "enrollment": enrollment,
        "mark": mark,
        "status": mark.status if mark else "",
        "markable": markable,
        "off": off,
        "clearable": clearable,
        "student_name": student_name,
        "cell_id": f"cell-{enrollment.pk}-{lesson.pk}",
    }


class GroupAttendanceView(AttendanceScreen, TemplateView):
    """The sheet «students × lessons» of one group and month (``?month=YYYY-MM``)."""

    template_name = "attendance/group_attendance.html"

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        self.group = self.scoped_group(kwargs["pk"])
        if "month" in request.GET:
            form = SheetMonthForm(request.GET)
            if not form.is_valid():
                return HttpResponseBadRequest(_("Choose a month as YYYY-MM."))
            self.month = form.cleaned_data["month"]
        else:
            self.month = timezone.localdate().replace(day=1)
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        user = self.request.user
        group = self.group
        month = self.month
        next_month = _shift_month(month, 1)
        lessons = list(Lesson.objects.filter(group=group).for_month(month.year, month.month))
        # ASSUMPTION(Q-07): a student is a row for the months their enrollment
        # covers; outside its dates the cells are empty and inactive.
        enrollments = list(
            Enrollment.objects.filter(group=group, start_date__lt=next_month)
            .filter(Q(end_date__isnull=True) | Q(end_date__gte=month))
            .select_related("student")
            .order_by("status", "student__last_name", "student__first_name", "pk")
        )
        marks = Attendance.objects.filter(lesson__in=lessons, enrollment__in=enrollments)
        mark_map = {(mark.enrollment_id, mark.lesson_id): mark for mark in marks}
        can_mark = can_mark_attendance(user, group)
        can_manage = can_manage_lessons(user, group)
        openable = set(
            visible_students(
                Student.objects.filter(pk__in=[e.student_id for e in enrollments]), user
            ).values_list("pk", flat=True)
        )
        rows = []
        for enrollment in enrollments:
            student = enrollment.student
            name = str(student)
            rows.append(
                {
                    "enrollment": enrollment,
                    "student": student,
                    "student_url": student.get_absolute_url() if student.pk in openable else None,
                    "cells": [
                        cell_context(
                            lesson=lesson,
                            enrollment=enrollment,
                            mark=mark_map.get((enrollment.pk, lesson.pk)),
                            can_mark=can_mark,
                            student_name=name,
                        )
                        for lesson in lessons
                    ],
                }
            )
        columns = [
            {"lesson": lesson, "actions": _lesson_actions(lesson) if can_manage else []}
            for lesson in lessons
        ]
        context.update(
            page_title=_("Attendance"),
            group=group,
            month=month,
            prev_month_url=sheet_url(group.pk, _shift_month(month, -1)),
            next_month_url=sheet_url(group.pk, next_month),
            columns=columns,
            lessons=lessons,
            rows=rows,
            can_mark=can_mark,
            can_manage=can_manage,
            show_billing=can_see_billing(user),
            is_archived=group.is_archived,
            mark_url=links.mark_url(group.pk),
            open_month_url=links.open_month_url(group.pk),
            back_url=group.get_absolute_url(),
            current_url=self.request.get_full_path(),
        )
        return context


# --- actions on the group -----------------------------------------------------


class OpenMonthView(AttendanceScreen, View):
    """POST ``billing_month=YYYY-MM``: create the month's lessons (admins, managers)."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        group = self.scoped_group(pk)
        if not can_manage_lessons(request.user, group):
            raise PermissionDenied
        form = OpenMonthForm(request.POST)
        if not form.is_valid():
            messages.error(request, _("Choose a month as YYYY-MM."))
            return HttpResponseRedirect(sheet_url(group.pk))
        month = form.cleaned_data["billing_month"]
        try:
            created = services.open_month(
                group, year=month.year, month=month.month, by=request.user
            )
        except ValidationError as error:
            for message in error.messages:
                messages.error(request, message)
        else:
            label = f"{month:%m.%Y}"
            if created:
                messages.success(
                    request,
                    _("Opened %(month)s: created %(count)s lesson(s).")
                    % {"month": label, "count": len(created)},
                )
            else:
                messages.info(
                    request,
                    _("All scheduled lessons for %(month)s are already open.") % {"month": label},
                )
        return HttpResponseRedirect(sheet_url(group.pk, month))


class MarkAttendanceView(AttendanceScreen, View):
    """POST ``lesson``, ``enrollment``, ``status`` (a mark or ``clear``): one cell.

    HTMX gets the cell back, also on a refusal (200, the message in the cell
    with ``role="alert"``, as the comment feed does). Malformed ids are a 400
    with ``HX-Reswap: none``: the row stays as it was. A plain POST goes back
    to the sheet.
    """

    http_method_names = ["post"]

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        group = self.scoped_group(pk)
        if not can_mark_attendance(request.user, group):
            raise PermissionDenied
        form = MarkAttendanceForm(request.POST)
        form.is_valid()
        if "lesson" in form.errors or "enrollment" in form.errors:
            response = HttpResponseBadRequest(_("Choose a lesson and a student of this group."))
            response["HX-Reswap"] = "none"
            return response
        lesson = get_object_or_404(
            Lesson.objects.filter(group=group), pk=form.cleaned_data["lesson"]
        )
        enrollment = get_object_or_404(
            Enrollment.objects.filter(group=group).select_related("student"),
            pk=form.cleaned_data["enrollment"],
        )
        error = None
        if "status" in form.errors:
            error = _("Choose a valid attendance mark.")
        else:
            try:
                services.set_attendance(
                    lesson, enrollment, status=form.status_or_none(), by=request.user
                )
            except ValidationError as exc:
                error = " ".join(exc.messages)
        if not _is_htmx(request):
            if error:
                messages.error(request, error)
            return HttpResponseRedirect(lesson_sheet_url(lesson))
        lesson.refresh_from_db()
        mark = Attendance.objects.filter(lesson=lesson, enrollment=enrollment).first()
        context = cell_context(
            lesson=lesson,
            enrollment=enrollment,
            mark=mark,
            can_mark=True,
            student_name=str(enrollment.student),
        )
        context.update(error=error, refocus=True, mark_url=request.path)
        return render(request, "attendance/_cell.html", context)


# --- actions on one lesson ----------------------------------------------------


class LessonScreen(AttendanceScreen):
    """A lesson of a group inside the scope (else 404), for who manages lessons (else 403)."""

    @cached_property
    def lesson(self) -> Lesson:
        groups = self.scope_queryset(Group.all_objects.all(), self.request.user)
        lesson = get_object_or_404(
            Lesson.objects.filter(group__in=groups).select_related("group"), pk=self.kwargs["pk"]
        )
        if not can_manage_lessons(self.request.user, lesson.group):
            raise PermissionDenied
        return lesson

    def get_lesson(self) -> Lesson:
        return self.lesson

    def back_url(self) -> str:
        next_url = safe_next_url(
            self.request, self.request.POST.get("next") or self.request.GET.get("next")
        )
        return next_url or lesson_sheet_url(self.lesson)


class LessonActionView(LessonScreen, View):
    """POST-only change of a lesson's status, then back to the sheet."""

    http_method_names = ["post"]
    success_message = ""

    def change(self, lesson: Lesson) -> Lesson:
        raise NotImplementedError

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        lesson = self.lesson
        try:
            self.change(lesson)
        except ValidationError as error:
            for message in error.messages:
                messages.error(request, message)
        else:
            messages.success(request, self.success_message % {"date": f"{lesson.date:%d.%m.%Y}"})
        return HttpResponseRedirect(self.back_url())


class CancelLessonView(LessonActionView):
    def change(self, lesson: Lesson) -> Lesson:
        self.success_message = _("Lesson %(date)s cancelled.")
        return services.cancel_lesson(lesson, by=self.request.user)


class ReplanLessonView(LessonActionView):
    def change(self, lesson: Lesson) -> Lesson:
        self.success_message = _("Lesson %(date)s is back to plan.")
        return services.replan_lesson(lesson, by=self.request.user)


class RescheduleLessonView(LessonScreen, FormView):
    template_name = "ui/form.html"
    form_class = RescheduleLessonForm

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        self.get_lesson()  # 404 / 403 before the form
        return super().get(request, *args, **kwargs)

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        self.get_lesson()
        return super().post(request, *args, **kwargs)

    def get_initial(self) -> dict[str, Any]:
        return {
            "rescheduled_to_date": self.lesson.rescheduled_to_date or self.lesson.date,
            "rescheduled_to_time": self.lesson.rescheduled_to_time or self.lesson.start_time,
        }

    def get_success_url(self) -> str:
        return self.back_url()

    def form_valid(self, form: RescheduleLessonForm) -> HttpResponse:
        try:
            services.reschedule_lesson(
                self.lesson,
                rescheduled_to_date=form.cleaned_data["rescheduled_to_date"],
                rescheduled_to_time=form.cleaned_data.get("rescheduled_to_time"),
                by=self.request.user,
            )
        except ValidationError as error:
            add_validation_error(form, error)
            return self.form_invalid(form)
        messages.success(
            self.request,
            _("Lesson %(date)s rescheduled.") % {"date": f"{self.lesson.date:%d.%m.%Y}"},
        )
        return HttpResponseRedirect(self.get_success_url())

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context.update(
            page_title=_("Reschedule lesson %(date)s") % {"date": f"{self.lesson.date:%d.%m.%Y}"},
            cancel_url=self.get_success_url(),
        )
        return context
