"""Attendance screens: a group's sheet (students × lessons of a month),
opening a month, marking attendance, and cancelling / moving / replanning a lesson.

Every screen shares ``AttendanceSection``: any staff role may open it, and
``visible_groups`` is its ``scope_queryset``. The bulk marking POST returns a
403 for anyone outside the marking policy, including another teacher.
An archived group's sheet opens read-only. Changes go through ``services``.
"""

from __future__ import annotations

import calendar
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
from django.utils.translation import ngettext
from django.views import View
from django.views.generic import FormView, TemplateView

from apps.core.months import shift_month
from apps.core.versions import EditVersion
from apps.groups.models import Enrollment, Group
from apps.groups.policy import visible_groups
from apps.realtime.topics import topic_for
from apps.students.models import Student
from apps.students.policy import visible_students
from apps.ui.forms import add_validation_error
from apps.ui.versions import VersionedFormMixin
from apps.ui.views import ReadRequiredMixin, ScreenMixin, SectionAccessMixin, safe_next_url

from . import annotations, links, services
from .forms import MarkAttendanceForm, OpenMonthForm, RescheduleLessonForm, SheetMonthForm
from .links import lesson_sheet_url, sheet_url
from .models import Attendance, Lesson, LessonStatus, enrollment_covers
from .policy import (
    ATTENDANCE_READ_ROLES,
    LESSON_MANAGER_ROLES,
    can_manage_lessons,
    can_mark_attendance,
    can_see_billing,
)
from .realtime import attendance_topic


def _first_error(form) -> str:
    """The form's own message (a bad format, a month out of range), for a page
    that shows it as a message rather than next to a field."""
    return next(iter(form.errors.values()))[0]


def _removed_marks_message(request: HttpRequest, removed: int) -> None:
    if removed:
        messages.info(request, _("Marks removed: %(count)s.") % {"count": removed})


def _is_htmx(request: HttpRequest) -> bool:
    return request.headers.get("HX-Request") == "true"


def _lesson_back_url(request: HttpRequest, lesson: Lesson) -> str:
    next_url = safe_next_url(request, request.POST.get("next") or request.GET.get("next"))
    return next_url or lesson_sheet_url(lesson)


class AttendanceSection(SectionAccessMixin, ScreenMixin):
    """Shared by every attendance screen: who opens them and which groups they reach."""

    model = Group
    section_key = "groups"
    list_url_name = "groups:group_list"
    read_roles = ATTENDANCE_READ_ROLES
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


def _lesson_actions(
    lesson: Lesson, *, can_manage: bool, has_empty_cells: bool
) -> list[dict[str, Any]]:
    """The column menu for the user's available actions."""
    actions = []
    if has_empty_cells:
        actions.append(
            {
                "label": _("Mark the rest present"),
                "url": reverse("attendance:lesson_mark_rest_present", args=[lesson.pk]),
                "method": "post",
            }
        )
    allowed = lesson.allowed_statuses if can_manage else frozenset()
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
    note: str = "",
) -> dict[str, Any]:
    """What ``_cell.html`` needs for one cell of the sheet."""
    # ASSUMPTION(Q-07): outside the enrollment's dates a cell is off (grey, inactive).
    off = not lesson.accepts_attendance or not enrollment_covers(enrollment, lesson.effective_date)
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
        "note": note,
    }


class GroupAttendanceView(AttendanceScreen, TemplateView):
    """The sheet «students × lessons» of one group and month (``?month=YYYY-MM``)."""

    template_name = "attendance/group_attendance.html"
    live_fragments = {"attendance-sheet": "attendance/sheet_fragment.html"}

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        self.group = self.scoped_group(kwargs["pk"])
        if "month" in request.GET:
            form = SheetMonthForm(request.GET)
            if not form.is_valid():
                return HttpResponseBadRequest(_first_error(form))
            self.month = form.cleaned_data["month"]
        else:
            self.month = timezone.localdate().replace(day=1)
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        user = self.request.user
        group = self.group
        month = self.month
        month_end = month.replace(day=calendar.monthrange(month.year, month.month)[1])
        lessons = list(Lesson.objects.filter(group=group).for_month(month.year, month.month))
        # ASSUMPTION(Q-07): a student is a row for the months their enrollment
        # covers; outside its dates the cells are grey and inactive.
        covers_month = Q(archived_at__isnull=True, start_date__lte=month_end) & (
            Q(end_date__isnull=True) | Q(end_date__gte=month)
        )
        # ASSUMPTION(Q-11): an enrollment that still has marks this month is a
        # row too (a leave or transfer recorded back to an earlier month, an
        # archived enrollment), so those marks can be seen and removed.
        has_marks = Q(
            pk__in=Attendance.objects.filter(lesson__in=[x.pk for x in lessons]).values(
                "enrollment"
            )
        )
        enrollments = list(
            Enrollment.all_objects.filter(group=group)
            .filter(covers_month | has_marks)
            .select_related("student")
            .order_by("status", "student__last_name", "student__first_name", "pk")
        )
        marks = Attendance.objects.filter(lesson__in=lessons, enrollment__in=enrollments)
        mark_map = {(mark.enrollment_id, mark.lesson_id): mark for mark in marks}
        # Q-21: the «Worked off» notes of the sheet's marks, one call for the
        # whole sheet (each registered note function is one query).
        notes = annotations.mark_notes([mark.pk for mark in marks])
        can_mark = can_mark_attendance(user, group)
        can_manage = can_manage_lessons(user, group)
        openable = set(
            visible_students(
                Student.objects.filter(pk__in=[e.student_id for e in enrollments]), user
            ).values_list("pk", flat=True)
        )
        rows = []
        lessons_with_empty_cells = set()
        for enrollment in enrollments:
            student = enrollment.student
            name = str(student)
            cells = [
                cell_context(
                    lesson=lesson,
                    enrollment=enrollment,
                    mark=(mark := mark_map.get((enrollment.pk, lesson.pk))),
                    can_mark=can_mark,
                    student_name=name,
                    note=notes.get(mark.pk, "") if mark else "",
                )
                for lesson in lessons
            ]
            lessons_with_empty_cells.update(
                cell["lesson"].pk for cell in cells if cell["markable"] and cell["mark"] is None
            )
            rows.append(
                {
                    "enrollment": enrollment,
                    "student": student,
                    "student_url": student.get_absolute_url() if student.pk in openable else None,
                    "cells": cells,
                }
            )
        columns = [
            {
                "lesson": lesson,
                "actions": _lesson_actions(
                    lesson,
                    can_manage=can_manage,
                    has_empty_cells=lesson.pk in lessons_with_empty_cells,
                ),
            }
            for lesson in lessons
        ]
        context.update(
            page_title=_("Attendance"),
            realtime_topic=attendance_topic(group),
            group_topic=topic_for(group),
            group=group,
            month=month,
            prev_month_url=_month_url(group.pk, shift_month(month, -1)),
            next_month_url=_month_url(group.pk, shift_month(month, 1)),
            columns=columns,
            today=timezone.localdate(),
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


def _month_url(group_pk: int, month: datetime.date | None) -> str | None:
    """No link past the CRM's first or last month."""
    return sheet_url(group_pk, month) if month is not None else None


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
            messages.error(request, _first_error(form))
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
        # Archived enrollments too: their leftover marks can be removed (Q-11).
        enrollment = get_object_or_404(
            Enrollment.all_objects.filter(group=group).select_related("student"),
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
            note=annotations.mark_notes([mark.pk]).get(mark.pk, "") if mark else "",
        )
        context.update(error=error, refocus=True, mark_url=request.path)
        return render(request, "attendance/_cell.html", context)


# --- actions on one lesson ----------------------------------------------------


class MarkRestPresentView(AttendanceScreen, View):
    """POST-only attendance action for all currently empty, markable cells."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        lesson = get_object_or_404(Lesson.objects.select_related("group"), pk=pk)
        if not can_mark_attendance(request.user, lesson.group):
            raise PermissionDenied
        try:
            count = services.mark_rest_present(lesson, by=request.user)
        except ValidationError as error:
            for message in error.messages:
                messages.error(request, message)
        else:
            if count:
                messages.success(
                    request,
                    ngettext("Marked present: %(count)d", "Marked present: %(count)d", count)
                    % {"count": count},
                )
            else:
                messages.info(request, _("There are no remaining cells to mark."))
        return HttpResponseRedirect(_lesson_back_url(request, lesson))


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
        return _lesson_back_url(self.request, self.lesson)


class LessonActionView(LessonScreen, View):
    """POST-only change of a lesson's status, then back to the sheet."""

    http_method_names = ["post"]

    def change(self, lesson: Lesson) -> services.LessonChange:
        raise NotImplementedError

    def success_message(self) -> str:
        raise NotImplementedError

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        lesson = self.lesson
        # Named by the day it takes place now, as on the sheet's column.
        day = f"{lesson.effective_date:%d.%m.%Y}"
        try:
            change = self.change(lesson)
        except ValidationError as error:
            for message in error.messages:
                messages.error(request, message)
        else:
            messages.success(request, self.success_message() % {"date": day})
            _removed_marks_message(request, change.removed_marks)
        return HttpResponseRedirect(self.back_url())


class CancelLessonView(LessonActionView):
    def change(self, lesson: Lesson) -> services.LessonChange:
        return services.cancel_lesson(lesson, by=self.request.user)

    def success_message(self) -> str:
        return _("Lesson %(date)s cancelled.")


class ReplanLessonView(LessonActionView):
    def change(self, lesson: Lesson) -> services.LessonChange:
        return services.replan_lesson(lesson, by=self.request.user)

    def success_message(self) -> str:
        return _("Lesson %(date)s is back to plan.")


class RescheduleLessonView(LessonScreen, VersionedFormMixin, FormView):
    template_name = "ui/form.html"
    form_class = RescheduleLessonForm

    def get_edit_record(self, form):
        return self.lesson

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
        day = f"{self.lesson.effective_date:%d.%m.%Y}"
        try:
            change = services.reschedule_lesson(
                self.lesson,
                rescheduled_to_date=form.cleaned_data["rescheduled_to_date"],
                rescheduled_to_time=form.cleaned_data.get("rescheduled_to_time"),
                by=self.request.user,
                version=EditVersion.from_form(form),
            )
        except ValidationError as error:
            add_validation_error(form, error)
            return self.form_invalid(form)
        moved = change.lesson
        messages.success(
            self.request,
            _("Lesson %(date)s moved to %(new)s.")
            % {"date": day, "new": f"{moved.effective_date:%d.%m.%Y} {moved.effective_time:%H:%M}"},
        )
        _removed_marks_message(self.request, change.removed_marks)
        return HttpResponseRedirect(self.get_success_url())

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context.update(
            realtime_topic=attendance_topic(self.lesson.group),
            page_title=_("Reschedule lesson %(date)s")
            % {"date": f"{self.lesson.effective_date:%d.%m.%Y}"},
            cancel_url=self.get_success_url(),
        )
        return context
