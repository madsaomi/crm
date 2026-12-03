"""Group screens: list with filters, card, add / edit, and the enrollment
pages nested under a group (enroll, transfer, mark as left).

A top-level section ("Groups" in the header). Administrators and managers
change groups and enroll students; supporters read them; teachers read and
comment on their own groups only (``policy.visible_groups`` is the
section's ``scope_queryset``, so another teacher's group is a 404 on every
screen). The enrollment pages call ``services``, which lock the group so a
full group cannot be over-booked.
"""

from __future__ import annotations

import datetime
from collections.abc import Iterable
from functools import cached_property
from typing import Any
from urllib.parse import urlencode

from django.db.models import Model, Q, QuerySet
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.text import capfirst
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from django.views.generic import FormView

from apps.accounts.models import User
from apps.accounts.roles import Role, user_role
from apps.catalog.choices import branch_choices, direction_choices
from apps.comments.host import CommentFeedMixin
from apps.comments.models import Comment
from apps.core.versions import EditVersion
from apps.students.models import Student
from apps.students.policy import can_see_contacts, visible_students
from apps.students.search import render_picker_results, student_search_condition
from apps.ui.activity import Note, build_activity
from apps.ui.exports import ExcelExportMixin
from apps.ui.listing import Column, ListFilter
from apps.ui.versions import VersionedFormMixin
from apps.ui.views import (
    ArchivableDetailView,
    ArchivableListView,
    ArchiveView,
    RestoreView,
    ScreenMixin,
    SectionAccessMixin,
    WriteCreateView,
    WriteFormView,
    WriteUpdateView,
    safe_next_url,
)

from . import services
from .enrollment_table import group_enrollments_table
from .events import notify_enrolled
from .forms import EnrollForm, LeaveForm, PickGroupForm, TransferForm
from .models import Enrollment, Group, GroupStatus, _short_name
from .policy import (
    can_see_contracts,
    can_see_price,
    history_withheld_fields,
    visible_enrollments,
    visible_groups,
)
from .seats import is_full, seats_label, with_enrolled_count, with_free_seats
from .weekdays import DaysPattern, pattern_condition

GROUP_RELATIONS = (
    "direction",
    "level",
    "textbook",
    "teacher",
    "room__branch",
    "responsible_manager",
)


class GroupSection(SectionAccessMixin, ScreenMixin):
    """Shared by every group screen; ``archivable_urls`` checks the views agree."""

    model = Group
    section_key = "groups"
    url_prefix = "groups:group"
    read_roles = (Role.ADMIN, Role.MANAGER, Role.SUPPORTER, Role.TEACHER)
    write_roles = (Role.ADMIN, Role.MANAGER)

    @classmethod
    def scope_queryset(cls, queryset: QuerySet, user) -> QuerySet:
        return visible_groups(queryset, user)


# --- list filters --------------------------------------------------------


def _teacher_choices(user) -> Iterable[tuple[int, str]]:
    """Teachers of the groups ``user`` may see (a teacher: only themselves)."""
    groups = visible_groups(Group.objects.all(), user)
    teachers = User.objects.filter(pk__in=groups.values("teacher")).order_by(
        "first_name", "last_name", "username"
    )
    return [(teacher.pk, str(teacher)) for teacher in teachers]


def _my_groups_choices(user) -> Iterable[tuple[int, str]]:
    """Only a manager has groups of their own to pick."""
    if user_role(user) != Role.MANAGER:
        return []
    return [(user.pk, _("Only mine"))]


def _parse_time(word: str) -> datetime.time | None:
    """``"9:00"`` / ``"09:00"`` → a time; anything else → ``None``."""
    try:
        return datetime.datetime.strptime(word, "%H:%M").time()
    except ValueError:
        return None


def _slot(group: Group) -> str:
    return f"{group.days_label} {group.start_time:%H:%M}–{group.end_time:%H:%M}"


class GroupListView(ExcelExportMixin, GroupSection, ArchivableListView):
    export_url_name = "groups:group_export"
    select_related = GROUP_RELATIONS
    filters = (
        ListFilter(
            param="branch", label=_("Branch"), lookup="room__branch", choices=branch_choices
        ),
        ListFilter(
            param="direction", label=_("Direction"), lookup="direction", choices=direction_choices
        ),
        ListFilter(param="teacher", label=_("Teacher"), lookup="teacher", choices=_teacher_choices),
        ListFilter(
            param="status",
            label=_("Status"),
            lookup="status",
            choices=lambda user: GroupStatus.choices,
        ),
        ListFilter(
            param="days",
            label=_("Days"),
            lookup=pattern_condition,
            choices=lambda user: DaysPattern.choices,
        ),
        ListFilter(
            param="mine",
            label=_("My groups"),
            lookup="responsible_manager",
            choices=_my_groups_choices,
        ),
    )
    columns = (
        Column(
            label=_("Group"),
            value="name",
            link=Group.get_absolute_url,
            sort="direction__name",
            nowrap=True,
        ),
        Column(
            label=_("Room"),
            value=lambda group: group.room.name,
            sort="room__name",
            nowrap=True,
        ),
        Column(label=_("Days and time"), value=_slot, sort="start_time", nowrap=True),
        Column(
            label=_("Teacher"),
            value=lambda group: _short_name(group.teacher),
            sort="teacher__last_name",
            nowrap=True,
        ),
        Column(
            label=_("Students / seats"),
            value=seats_label,
            template_name="groups/_seats_cell.html",
            sort="enrolled_count",
        ),
        Column(
            label=_("Status"),
            value=lambda group: group.get_status_display(),
            template_name="groups/_status_cell.html",
            sort="status",
        ),
    )
    empty_text = _("No groups yet.")

    def get_base_queryset(self) -> QuerySet:
        return with_enrolled_count(super().get_base_queryset())

    def get_search_condition(self, term: str) -> Q:
        """Every word must match a part of the shown name (teacher, level, days
        as MWF / TTS, start time as 9:00) or the direction or room."""
        condition = Q()
        for word in term.split():
            matches = (
                Q(teacher__first_name__icontains=word)
                | Q(teacher__last_name__icontains=word)
                | Q(teacher__username__icontains=word)
                | Q(level__name__icontains=word)
                | Q(direction__name__icontains=word)
                | Q(room__name__icontains=word)
            )
            if word.lower() in (DaysPattern.MWF, DaysPattern.TTS):
                matches |= Q(weekdays=DaysPattern(word.lower()).mask)
            start = _parse_time(word)
            if start is not None:
                matches |= Q(start_time=start)
            condition &= matches
        return condition


class GroupDetailView(GroupSection, CommentFeedMixin, ArchivableDetailView):
    """The group card: details, the group's students, comments, history.

    Teachers comment on their own groups (the section's scope); who may
    change groups also enrolls, transfers and marks students as left here.
    """

    show_record_presence = True
    live_fragments = {
        "group-details": "groups/group_details_fragment.html",
        "group-students": "groups/group_students_fragment.html",
    }

    template_name = "groups/group_detail.html"
    comment_roles = (Role.ADMIN, Role.MANAGER, Role.SUPPORTER, Role.TEACHER)

    def get_queryset(self) -> QuerySet:
        return with_enrolled_count(super().get_queryset().select_related(*GROUP_RELATIONS))

    def get_history_withheld_fields(self) -> dict[type[Model], frozenset[str]]:
        return history_withheld_fields(self.request.user)

    def get_history_records(self) -> list[Model]:
        return [*super().get_history_records(), *Enrollment.all_objects.filter(group=self.object)]

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        group = self.object
        user = self.request.user
        can_change = self.can_write(user)
        can_enroll = can_change and group.enrollment_refusal(enrolled=group.enrolled_count) is None
        context.update(
            show_price=can_see_price(user),
            seats=seats_label(group),
            is_full=is_full(group),
            enrollments=group_enrollments_table(group, user, can_change=can_change),
            enroll_url=reverse(self.url_name("enroll"), args=[group.pk]) if can_enroll else None,
        )
        # One feed: the comments (shown as written) and the card's history.
        feed = context["comment_feed"]
        context["activity"] = build_activity(
            [
                Note(at=item.comment.created_at, author=item.comment.author, payload=item)
                for item in feed.items
            ],
            context["history"],
            hidden_kinds=[capfirst(Comment._meta.verbose_name)],
        )
        return context


class GroupFormMixin:
    template_name = "groups/group_form.html"

    def get_success_url(self) -> str:
        return self.object.get_absolute_url()

    def save_forms(self, form) -> Group:
        # The form checked the schedule already; ``save_group`` checks it again
        # with the room and teacher locked, so a concurrent save cannot slip in.
        return services.save_group(form.save(commit=False), by=self.request.user)


class GroupArchiveView(GroupSection, ArchiveView):
    """A group with students is not archived: they must be transferred or leave first."""

    def archive_record(self, obj: Group) -> bool:
        return services.archive_group(obj, by=self.request.user)


class GroupRestoreView(GroupSection, RestoreView):
    """Restores with the room and teacher locked, so the overlap check is race-safe."""

    def restore_record(self, obj: Group) -> bool:
        return services.restore_group(obj, by=self.request.user)


class GroupCreateView(GroupSection, GroupFormMixin, WriteCreateView):
    pass


class GroupUpdateView(GroupSection, GroupFormMixin, WriteUpdateView):
    show_record_presence = True

    def get_cancel_url(self) -> str:
        return self.object.get_absolute_url()


# --- enrollments (nested under the group) ------------------------------------


class EnrollmentDetailView(GroupSection, ArchivableDetailView):
    model = Enrollment
    pk_url_kwarg = "enrollment_pk"
    template_name = "groups/enrollment_detail.html"
    show_record_presence = True
    live_fragments = {"enrollment-details": "groups/enrollment_fragment.html"}

    @classmethod
    def scope_queryset(cls, queryset, user):
        return visible_enrollments(queryset, user)

    def get_queryset(self):
        return (
            super()
            .get_queryset()
            .filter(group_id=self.kwargs["pk"])
            .select_related("student", "group__teacher", "group__level")
        )

    def _url(self, screen, allowed):
        return None

    def get_history_withheld_fields(self):
        return history_withheld_fields(self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        record = self.object
        user = self.request.user
        context.update(
            show_contract=can_see_contracts(user),
            student_url=(
                record.student.get_absolute_url()
                if visible_students(Student.objects.filter(pk=record.student_id), user).exists()
                else None
            ),
        )
        return context


class GroupChildFormView(GroupSection, WriteFormView, FormView):
    """A form page about one group (``groups/<pk>/...``), for ``write_roles``.

    The group is looked up inside the section's scope (not archived); after
    saving, or on "Cancel", the page goes back to ``?next=`` when it is a page
    of this site, else to the group card.
    """

    @cached_property
    def group(self) -> Group:
        groups = with_enrolled_count(Group.objects.select_related("teacher", "level"))
        return get_object_or_404(
            self.scope_queryset(groups, self.request.user), pk=self.kwargs["pk"]
        )

    def get_next_url(self) -> str | None:
        return safe_next_url(self.request, self.request.GET.get("next"))

    def get_success_url(self) -> str:
        return self.get_next_url() or self.group.get_absolute_url()

    def get_cancel_url(self) -> str:
        return self.get_success_url()

    def get_page_title(self) -> str:
        raise NotImplementedError

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context.update(page_title=self.get_page_title(), group=self.group)
        return context


class EnrollmentChildMixin(VersionedFormMixin):
    """Pages about one active enrollment of the group (``.../enrollments/<pk>/...``)."""

    show_record_presence = True
    group: Group
    kwargs: dict[str, Any]

    @cached_property
    def enrollment(self) -> Enrollment:
        enrollments = Enrollment.objects.filter(group=self.group).select_related("student")
        if self.request.method == "GET":
            enrollments = enrollments.active()
        return get_object_or_404(enrollments, pk=self.kwargs["enrollment_pk"])

    def get_edit_record(self, form):
        return self.enrollment


class EnrollView(GroupChildFormView):
    """Enroll a student; the list of students can be narrowed by name (``?q=``)."""

    form_class = EnrollForm
    template_name = "groups/enroll_form.html"
    success_message = _("The student is enrolled.")

    def get(self, request, *args, **kwargs):
        if request.GET.get("student_picker") == "1":
            return render_picker_results(request, self.student_choices())
        return super().get(request, *args, **kwargs)

    def get_page_title(self) -> str:
        return gettext("Enrollment: %(group)s") % {"group": self.group}

    def get_search_term(self) -> str:
        return self.request.GET.get("q", "").strip()

    def student_choices(self) -> QuerySet:
        """Students the user may reach who do not study in this group yet."""
        user = self.request.user
        studying = Enrollment.objects.active().filter(group=self.group).values("student")
        students = visible_students(Student.objects.exclude(pk__in=studying), user)
        term = self.get_search_term()
        if term:
            condition = student_search_condition(term, by_phone=can_see_contacts(user))
            students = students.filter(condition).distinct()
        return students.order_by("last_name", "first_name", "pk")

    def get_form_kwargs(self) -> dict[str, Any]:
        return {**super().get_form_kwargs(), "students": self.student_choices()}

    def get_initial(self) -> dict[str, Any]:
        group = self.group
        first_lesson = group.next_lesson_on_or_after(timezone.localdate())
        initial: dict[str, Any] = {"start_date": first_lesson or group.start_date}
        # A link from an application puts the student in (the list still works).
        raw_student = self.request.GET.get("student", "")
        try:
            student_pk = int(raw_student)
        except (TypeError, ValueError):
            student_pk = None
        if student_pk and self.student_choices().filter(pk=student_pk).exists():
            initial["student"] = student_pk
        return initial

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        next_url = self.get_next_url()
        search = self.get_search_term()
        reset_url = self.request.path
        if next_url:
            reset_url += "?" + urlencode({"next": next_url})
        context.update(
            search=search,
            next=next_url,
            reset_url=reset_url,
            has_matches=bool(search) and context["form"].fields["student"].queryset.exists(),
            student_picker_url=(
                self.request.path + "?" + urlencode({"student_picker": "1", "q": search})
            ),
        )
        return context

    def save_forms(self, form: EnrollForm) -> Enrollment:
        data = form.cleaned_data
        enrollment = services.enroll(
            data["student"],
            self.group,
            contract_number=data["contract_number"],
            start_date=data["start_date"],
            textbook_given=data["textbook_given"],
            by=self.request.user,
        )
        # Other apps may follow the enrollment (the waitlist marks its
        # application enrolled); they are told, not imported.
        notify_enrolled(self.request, enrollment)
        return enrollment


class StudentEnrollPickView(GroupSection, WriteFormView, FormView):
    """«Enroll in a group» from the student card: pick a group, then go on to
    that group's «Enroll» page with the student filled in. That page does the
    enrolling (and its checks) and comes back to the student card (``?next=``),
    so nothing is saved here."""

    form_class = PickGroupForm

    @cached_property
    def student(self) -> Student:
        students = visible_students(Student.objects.all(), self.request.user)
        return get_object_or_404(students, pk=self.kwargs["student_pk"])

    def target_groups(self) -> QuerySet:
        studying = Enrollment.objects.active().filter(student=self.student).values("group")
        groups = (
            Group.objects.exclude(status=GroupStatus.FINISHED)
            .exclude(pk__in=studying)
            .select_related("teacher", "level")
        )
        return with_free_seats(visible_groups(groups, self.request.user))

    def get_form_kwargs(self) -> dict[str, Any]:
        return {**super().get_form_kwargs(), "groups": self.target_groups()}

    def get_cancel_url(self) -> str:
        return self.student.get_absolute_url()

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        student_url = self.student.get_absolute_url()
        context.update(
            page_title=gettext("Enroll: %(student)s") % {"student": self.student},
            submit_label=_("Next"),
            breadcrumbs=[
                {
                    "label": capfirst(Student._meta.verbose_name_plural),
                    "url": reverse("students:student_list"),
                },
                {"label": str(self.student), "url": student_url},
            ],
        )
        return context

    def form_valid(self, form: PickGroupForm) -> HttpResponse:
        # Not ``super()``: that would save and say «Saved.» — nothing is saved yet.
        group = form.cleaned_data["group"]
        query = urlencode({"student": self.student.pk, "next": self.student.get_absolute_url()})
        return HttpResponseRedirect(reverse("groups:group_enroll", args=[group.pk]) + "?" + query)


class TransferView(EnrollmentChildMixin, GroupChildFormView):
    """Transfer to a group that has not finished and has a free seat."""

    form_class = TransferForm
    success_message = _("The student is transferred.")

    def get_page_title(self) -> str:
        return gettext("Transfer: %(student)s") % {"student": self.enrollment.student}

    def target_groups(self) -> QuerySet:
        groups = (
            Group.objects.exclude(status=GroupStatus.FINISHED)
            .exclude(pk=self.group.pk)
            .select_related("teacher", "level")
        )
        return with_free_seats(visible_groups(groups, self.request.user))

    def get_form_kwargs(self) -> dict[str, Any]:
        return {**super().get_form_kwargs(), "groups": self.target_groups()}

    def get_initial(self) -> dict[str, Any]:
        return {
            "contract_number": self.enrollment.contract_number,
            # The new start must come after the current one; today, unless that is too early.
            "start_date": max(
                timezone.localdate(),
                self.enrollment.start_date + datetime.timedelta(days=1),
            ),
        }

    def save_forms(self, form: TransferForm) -> Enrollment:
        data = form.cleaned_data
        return services.transfer(
            self.enrollment,
            data["group"],
            start_date=data["start_date"],
            contract_number=data["contract_number"],
            by=self.request.user,
            version=EditVersion.from_form(form),
        )


class LeaveView(EnrollmentChildMixin, GroupChildFormView):
    form_class = LeaveForm
    success_message = _("The student is marked as left.")

    def get_page_title(self) -> str:
        return gettext("Mark as left: %(student)s") % {"student": self.enrollment.student}

    def get_initial(self) -> dict[str, Any]:
        return {"end_date": timezone.localdate()}

    def save_forms(self, form: LeaveForm) -> Enrollment:
        data = form.cleaned_data
        return services.leave(
            self.enrollment,
            end_date=data["end_date"],
            left_reason=data["left_reason"],
            by=self.request.user,
            version=EditVersion.from_form(form),
        )
