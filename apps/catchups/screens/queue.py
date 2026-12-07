"""The absence queue and assigning its checked absences."""

from __future__ import annotations

from functools import cached_property
from typing import Any

from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic import TemplateView

from apps.catalog.choices import branch_choices
from apps.groups.models import Group
from apps.groups.policy import visible_groups
from apps.ui.bulk import bulk_actions_for
from apps.ui.views import ReadRequiredMixin, WriteRequiredMixin

from .. import links, queue, realtime
from .base import CatchUpSection, _go_back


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
