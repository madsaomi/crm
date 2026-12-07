"""The enrollment pages nested under a group: enroll, transfer, mark as left,
and the enrollment card. They call ``services``, which lock the group so a
full group cannot be over-booked."""

from __future__ import annotations

import datetime
from functools import cached_property
from typing import Any
from urllib.parse import urlencode

from django.db.models import QuerySet
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.text import capfirst
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from django.views.generic import FormView

from apps.core.versions import EditVersion
from apps.students.models import Student
from apps.students.policy import visible_students
from apps.students.search import render_picker_results, scoped_student_search
from apps.ui.versions import VersionedFormMixin
from apps.ui.views import ArchivableDetailView, WriteFormView, safe_next_url

from .. import services
from ..events import notify_enrolled
from ..forms import EnrollForm, LeaveForm, PickGroupForm, TransferForm
from ..models import Enrollment, Group, GroupStatus
from ..policy import (
    can_see_contracts,
    history_withheld_fields,
    visible_enrollments,
    visible_groups,
)
from ..seats import with_enrolled_count, with_free_seats
from .base import GroupSection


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
        studying = Enrollment.objects.active().filter(group=self.group).values("student")
        return scoped_student_search(
            Student.objects.exclude(pk__in=studying), self.request.user, self.get_search_term()
        )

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
