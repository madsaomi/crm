"""Views for group attendance sheets, opening months, and lesson changes."""

from __future__ import annotations

import datetime
from typing import Any

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic import FormView, TemplateView

from apps.groups.models import Enrollment, Group
from apps.groups.policy import visible_groups
from apps.students.models import Student
from apps.students.policy import visible_students
from apps.ui.views import redirect_back, safe_next_url

from . import services
from .forms import RescheduleLessonForm
from .models import Attendance, AttendanceStatus, Lesson, LessonStatus
from .policy import can_manage_lessons, can_mark_attendance, can_view_attendance


def _parse_month(raw: str | None) -> tuple[int, int]:
    """Parse ``YYYY-MM`` or default to today's year and month."""
    if raw:
        try:
            parts = raw.strip().split("-")
            if len(parts) == 2:
                year, month = int(parts[0]), int(parts[1])
                if 1 <= month <= 12 and 2000 <= year <= 2100:
                    return year, month
        except ValueError:
            pass
    today = timezone.localdate()
    return today.year, today.month


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    total = year * 12 + (month - 1) + delta
    return total // 12, total % 12 + 1


def _get_scoped_group(user, pk: int) -> Group:
    groups = visible_groups(Group.objects.select_related("teacher", "level", "room"), user)
    group = get_object_or_404(groups, pk=pk)
    if not can_view_attendance(user, group):
        raise PermissionDenied
    return group


def _cell_context(
    *,
    group: Group,
    lesson: Lesson,
    enrollment: Enrollment,
    attendance: Attendance | None,
    can_mark: bool,
    month_str: str,
) -> dict[str, Any]:
    return {
        "group": group,
        "lesson": lesson,
        "enrollment": enrollment,
        "attendance": attendance,
        "status": attendance.status if attendance else "",
        "can_mark": can_mark and lesson.status != LessonStatus.CANCELLED,
        "month_str": month_str,
        "statuses": AttendanceStatus.choices,
        "mark_url": reverse("attendance:mark_attendance", args=[group.pk]),
    }


class GroupAttendanceView(LoginRequiredMixin, TemplateView):
    """Spreadsheet-style attendance sheet (students × lessons) for one group & month."""

    template_name = "attendance/group_attendance.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        user = self.request.user
        group = _get_scoped_group(user, self.kwargs["pk"])
        year, month = _parse_month(self.request.GET.get("month"))
        month_str = f"{year:04d}-{month:02d}"
        prev_year, prev_month = _shift_month(year, month, -1)
        next_year, next_month = _shift_month(year, month, 1)

        billing_month = datetime.date(year, month, 1)
        lessons = list(
            Lesson.objects.filter(group=group)
            .filter(Q(billing_month=billing_month) | Q(date__year=year, date__month=month))
            .order_by("date", "start_time", "pk")
        )
        enrollments = list(
            Enrollment.objects.filter(group=group)
            .select_related("student")
            .order_by("status", "student__last_name", "student__first_name", "pk")
        )
        marks = Attendance.objects.filter(lesson__in=lessons, enrollment__in=enrollments)
        mark_map = {(mark.enrollment_id, mark.lesson_id): mark for mark in marks}

        can_mark = can_mark_attendance(user, group)
        openable_student_ids = set(
            visible_students(
                Student.objects.filter(pk__in=[e.student_id for e in enrollments]), user
            ).values_list("pk", flat=True)
        )

        rows = []
        for enrollment in enrollments:
            cells = [
                _cell_context(
                    group=group,
                    lesson=lesson,
                    enrollment=enrollment,
                    attendance=mark_map.get((enrollment.pk, lesson.pk)),
                    can_mark=can_mark,
                    month_str=month_str,
                )
                for lesson in lessons
            ]
            rows.append(
                {
                    "enrollment": enrollment,
                    "student": enrollment.student,
                    "student_url": (
                        enrollment.student.get_absolute_url()
                        if enrollment.student_id in openable_student_ids
                        else None
                    ),
                    "cells": cells,
                }
            )

        base_url = reverse("attendance:group_attendance", args=[group.pk])
        context.update(
            group=group,
            month_str=month_str,
            month_label=f"{month:02d}.{year:04d}",
            prev_month_url=f"{base_url}?month={prev_year:04d}-{prev_month:02d}",
            next_month_url=f"{base_url}?month={next_year:04d}-{next_month:02d}",
            lessons=lessons,
            rows=rows,
            can_mark=can_mark,
            can_manage=can_manage_lessons(user),
            open_month_url=reverse("attendance:open_month", args=[group.pk]),
            back_url=group.get_absolute_url(),
            section_key="groups",
            section_title=_("Groups"),
        )
        return context


class OpenMonthView(LoginRequiredMixin, View):
    """POST: generate lessons for a group's month."""

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        if not can_manage_lessons(request.user):
            raise PermissionDenied
        group = _get_scoped_group(request.user, pk)
        year, month = _parse_month(request.POST.get("month") or request.GET.get("month"))
        month_str = f"{year:04d}-{month:02d}"
        try:
            created = services.open_month(group, year=year, month=month, by=request.user)
        except ValidationError as exc:
            for msg in exc.messages:
                messages.error(request, msg)
        else:
            if created:
                messages.success(
                    request,
                    _("Opened %(month)s: created %(count)s lesson(s).")
                    % {"month": f"{month:02d}.{year:04d}", "count": len(created)},
                )
            else:
                messages.info(
                    request,
                    _("All scheduled lessons for %(month)s are already open.")
                    % {"month": f"{month:02d}.{year:04d}"},
                )
        url = f"{reverse('attendance:group_attendance', args=[group.pk])}?month={month_str}"
        return HttpResponseRedirect(url)


class MarkAttendanceView(LoginRequiredMixin, View):
    """POST (HTMX or standard): set or clear an attendance cell."""

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        group = _get_scoped_group(request.user, pk)
        if not can_mark_attendance(request.user, group):
            raise PermissionDenied

        lesson = get_object_or_404(
            Lesson.objects.filter(group=group), pk=request.POST.get("lesson_id")
        )
        enrollment = get_object_or_404(
            Enrollment.objects.filter(group=group).select_related("student"),
            pk=request.POST.get("enrollment_id"),
        )
        status = request.POST.get("status", "")
        month_str = request.POST.get("month") or f"{lesson.date:%Y-%m}"

        existing = Attendance.objects.filter(lesson=lesson, enrollment=enrollment).first()
        try:
            if status == "clear" or (existing and existing.status == status):
                services.clear_attendance(lesson, enrollment, by=request.user)
                attendance = None
            else:
                if status not in AttendanceStatus.values:
                    raise ValidationError({"status": _("Choose a valid attendance status.")})
                attendance = services.mark_attendance(
                    lesson, enrollment, status=status, by=request.user
                )
        except ValidationError as exc:
            if request.headers.get("HX-Request") == "true":
                return HttpResponse("; ".join(exc.messages), status=400)
            for msg in exc.messages:
                messages.error(request, msg)
            return HttpResponseRedirect(
                f"{reverse('attendance:group_attendance', args=[group.pk])}?month={month_str}"
            )

        if request.headers.get("HX-Request") == "true":
            ctx = _cell_context(
                group=group,
                lesson=lesson,
                enrollment=enrollment,
                attendance=attendance,
                can_mark=True,
                month_str=month_str,
            )
            return render(request, "attendance/_cell.html", ctx)

        return HttpResponseRedirect(
            f"{reverse('attendance:group_attendance', args=[group.pk])}?month={month_str}"
        )


class _LessonManageMixin(LoginRequiredMixin):
    def get_lesson(self) -> Lesson:
        if not can_manage_lessons(self.request.user):
            raise PermissionDenied
        return get_object_or_404(Lesson.objects.select_related("group"), pk=self.kwargs["pk"])


def _lesson_fallback_url(lesson: Lesson) -> str:
    base = reverse("attendance:group_attendance", args=[lesson.group_id])
    return f"{base}?month={lesson.date:%Y-%m}"


class CancelLessonView(_LessonManageMixin, View):
    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        lesson = self.get_lesson()
        services.cancel_lesson(lesson, by=request.user)
        messages.success(
            request, _("Lesson %(date)s cancelled.") % {"date": f"{lesson.date:%d.%m.%Y}"}
        )
        next_url = safe_next_url(request, request.POST.get("next") or request.GET.get("next"))
        return redirect_back(request, next_url or _lesson_fallback_url(lesson), keep_query=False)


class RestoreLessonPlannedView(_LessonManageMixin, View):
    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        lesson = self.get_lesson()
        services.restore_lesson_planned(lesson, by=request.user)
        messages.success(
            request, _("Lesson %(date)s restored to planned.") % {"date": f"{lesson.date:%d.%m.%Y}"}
        )
        next_url = safe_next_url(request, request.POST.get("next") or request.GET.get("next"))
        return redirect_back(request, next_url or _lesson_fallback_url(lesson), keep_query=False)


class RescheduleLessonView(_LessonManageMixin, FormView):
    template_name = "ui/form.html"
    form_class = RescheduleLessonForm

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        self.lesson = self.get_lesson()
        return super().dispatch(request, *args, **kwargs)

    def get_initial(self) -> dict[str, Any]:
        return {
            "to_date": self.lesson.rescheduled_to_date or self.lesson.date,
            "to_time": self.lesson.rescheduled_to_time or self.lesson.start_time,
        }

    def get_success_url(self) -> str:
        next_url = safe_next_url(self.request, self.request.GET.get("next"))
        return next_url or (
            f"{reverse('attendance:group_attendance', args=[self.lesson.group_id])}"
            f"?month={self.lesson.date:%Y-%m}"
        )

    def form_valid(self, form: RescheduleLessonForm) -> HttpResponse:
        try:
            services.reschedule_lesson(
                self.lesson,
                to_date=form.cleaned_data["to_date"],
                to_time=form.cleaned_data.get("to_time"),
                by=self.request.user,
            )
        except ValidationError as exc:
            for field, msgs in exc.message_dict.items():
                target_field = "to_date" if field == "rescheduled_to_date" else None
                for msg in msgs:
                    form.add_error(target_field, msg)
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
            list_url=self.get_success_url(),
            section_key="groups",
            section_title=_("Groups"),
        )
        return context
