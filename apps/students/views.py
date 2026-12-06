"""Student screens: list with search, card, add / edit with contacts.

A top-level section ("Students" in the header) without a sidebar. Managers
and administrators change students; managers, administrators and supporters
comment. Teachers read and comment on the students of their own groups only
(``policy.visible_students``; the rule is registered by the groups app) and
never see phone numbers: no contacts on the card or the list, no contact
changes in the history, no search by phone.
"""

from __future__ import annotations

import datetime
from typing import Any

from django.db.models import Model, Q, QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest, QueryDict
from django.shortcuts import get_object_or_404, render
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import SimpleLazyObject
from django.utils.translation import gettext_lazy as _
from django.views import View

from apps.accounts.roles import Role, is_admin
from apps.comments.forms import focused_comment_form
from apps.comments.host import CommentFeedMixin
from apps.ui.exports import ExcelExportMixin
from apps.ui.listing import Column, ListFilter
from apps.ui.views import (
    ArchivableDetailView,
    ArchivableListView,
    ArchiveView,
    InlineFormsetMixin,
    ReadRequiredMixin,
    ScreenMixin,
    SectionAccessMixin,
    WriteCreateView,
    WriteUpdateView,
    safe_next_url,
)

from .archiving import archive_student
from .forms import ContactFormSet
from .importing import same_person
from .models import MAX_GRADE, Contact, Family, OccupationType, Student
from .policy import can_see_contacts, visible_students
from .search import render_picker_results, student_search_condition
from .timeline_sources import timeline_context

LIST_CONTACTS = 2  # phones shown per row of the list
MAX_DUPLICATES = 5  # same-name students checked before a new one is saved


class StudentSection(SectionAccessMixin, ScreenMixin):
    """Shared by every student screen; ``archivable_urls`` checks the views agree."""

    model = Student
    section_key = "students"
    url_prefix = "students:student"
    read_roles = (Role.ADMIN, Role.MANAGER, Role.SUPPORTER, Role.TEACHER)
    write_roles = (Role.ADMIN, Role.MANAGER)

    @classmethod
    def scope_queryset(cls, queryset: QuerySet, user) -> QuerySet:
        return visible_students(queryset, user)


class StudentPickerView(StudentSection, ReadRequiredMixin, View):
    def get(self, request: HttpRequest) -> HttpResponse:
        students = self.scope_queryset(Student.objects.all(), request.user)
        term = request.GET.get("q", "").strip()
        if term:
            students = students.filter(
                student_search_condition(term, by_phone=can_see_contacts(request.user))
            )
        return render_picker_results(request, students.order_by("last_name", "first_name", "pk"))


def _primary_contact_summary(student: Student) -> str:
    contact = student.primary_contact
    return str(contact) if contact is not None else "—"


def _grade_choices(user):
    return [(grade, str(grade)) for grade in range(1, MAX_GRADE + 1)]


def _yes_no_choices(user):
    return [("1", _("Yes")), ("0", _("No"))]


# The cell links the number (tap-to-call on a phone); ``value`` stays the plain
# text the Excel export writes.
CONTACTS_COLUMN = Column(
    label=_("Primary contact"),
    value=_primary_contact_summary,
    nowrap=True,
    template_name="students/contact_cell.html",
)


class StudentListView(ExcelExportMixin, StudentSection, ArchivableListView):
    def saved_view_query(self, view) -> str:
        """A teacher cannot search phones: a shared view's search term is dropped."""
        query = super().saved_view_query(view)
        if can_see_contacts(self.request.user):
            return query
        params = QueryDict(query, mutable=True)
        params.pop("q", None)
        return params.urlencode()

    export_url_name = "students:student_export"
    select_related = ("family",)
    filters = (
        ListFilter(
            param="occupation",
            label=_("Occupation"),
            lookup="occupation_type",
            choices=lambda user: OccupationType.choices,
        ),
        ListFilter(param="grade", label=_("Grade / year"), lookup="grade", choices=_grade_choices),
        ListFilter(
            param="studied_before",
            label=_("Studied at the centre before"),
            lookup="studied_before",
            choices=_yes_no_choices,
        ),
    )
    columns = (
        Column(label="№", value="", row_number=True, numeric=True),
        Column(
            label=_("Full name"),
            value="full_name",
            link=Student.get_absolute_url,
            sort="last_name",
            nowrap=True,
        ),
        Column(
            label=_("School or university, grade / year"),
            value=lambda s: s.study_summary or "—",
        ),
        CONTACTS_COLUMN,
        Column(label=_("Family"), value=lambda s: s.family or "—"),
    )
    empty_text = _("No students yet.")

    def get_queryset(self) -> QuerySet:
        queryset = super().get_queryset()
        if can_see_contacts(self.request.user):
            queryset = queryset.prefetch_related("contacts")
        return queryset

    def get_base_columns(self) -> tuple[Column, ...]:
        if can_see_contacts(self.request.user):
            return self.columns
        return tuple(column for column in self.columns if column is not CONTACTS_COLUMN)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if is_admin(self.request.user):
            context["import_url"] = reverse("students:student_import")
        return context

    def get_search_condition(self, term: str) -> Q:
        return student_search_condition(term, by_phone=can_see_contacts(self.request.user))


class StudentDetailView(StudentSection, CommentFeedMixin, ArchivableDetailView):
    """The student card. Supporters comment too: they work with students who
    miss lessons; teachers comment on their own groups' students (the scope).

    Who may not see phones gets no contacts region and no contact changes in
    the history; brothers and sisters are listed only within the reader's scope.
    """

    show_record_presence = True
    audit_views = True  # ASSUMPTION(Q-24)

    template_name = "students/student_detail.html"
    comment_roles = (Role.ADMIN, Role.MANAGER, Role.SUPPORTER, Role.TEACHER)

    def get_queryset(self) -> QuerySet:
        return super().get_queryset().select_related("family")

    def shows_contacts(self) -> bool:
        return can_see_contacts(self.request.user)

    def get_history_records(self) -> list[Model]:
        records = list(super().get_history_records())
        if self.shows_contacts():
            records += Contact.all_objects.filter(student=self.object)
        return records

    def get_card_history(self, regions):
        # The card renders the timeline. Keep the legacy context available to callers.
        build_history = super().get_card_history
        return SimpleLazyObject(lambda: build_history(regions))

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        show_contacts = self.shows_contacts()
        birth_date = self.object.birth_date
        today = timezone.localdate()
        age = None
        if birth_date and birth_date <= today:
            age = (
                today.year
                - birth_date.year
                - ((today.month, today.day) < (birth_date.month, birth_date.day))
            )
        region_contexts = {
            region.fragment_id: region.content.context for region in context["card_regions"]
        }
        context.update(
            age=age,
            show_contacts=show_contacts,
            contacts=self.object.contacts.all() if show_contacts else (),
            embedded=self.live_target() == "record-tasks",
            siblings=self.scope_queryset(self.object.siblings(), self.request.user),
            student_money_topic=region_contexts.get("student-billing", {}).get("topic"),
            student_interaction_topic=region_contexts.get("interaction-feed", {}).get("topic"),
        )
        return context

    @classmethod
    def render_comment_response(cls, request, target, *, form=None, focus_text=False):
        # A saved change (no form with errors) also refreshes the timeline.
        refresh_timeline = form is None
        if form is None and focus_text:
            form = focused_comment_form()
        context = {"feed": cls.build_comment_feed(target, request.user, form=form)}
        if refresh_timeline:
            context["timeline"] = timeline_context(target, request.user)
        return TemplateResponse(request, "students/comment_form.html", context)


class StudentFormMixin(InlineFormsetMixin):
    template_name = "students/student_form.html"
    formset_class = ContactFormSet

    def get_success_url(self) -> str:
        return self.object.get_absolute_url()


class StudentCreateView(StudentSection, StudentFormMixin, WriteCreateView):
    """A new student; ``?family=<pk>`` (the card's «Add a brother or sister»)
    starts in that family, ``?next=`` is where «Cancel» goes back to.

    Before saving, students already in the CRM (archived ones too) with the
    same name are looked for by the import's rule (``importing.same_person``):
    a match holds the save once and is listed above the fields; ticking
    «confirm_new» saves anyway. Name only, never phone only: brothers and
    sisters share their parents' phones.
    """

    def get_initial(self) -> dict[str, Any]:
        initial = super().get_initial()
        raw = self.request.GET.get("family", "")
        family = Family.objects.filter(pk=int(raw)).first() if raw.isdecimal() else None
        if family is not None:
            initial["family"] = family.pk
            # A convenience: a sister's surname may need its ending changed.
            sibling = family.students.order_by("pk").first()
            if sibling is not None:
                initial["last_name"] = sibling.last_name
        return initial

    def get_cancel_url(self) -> str:
        return safe_next_url(self.request, self.request.GET.get("next")) or super().get_cancel_url()

    def form_valid(self, form) -> HttpResponse:
        if self.formset.is_valid() and self.request.POST.get("confirm_new") != "1":
            duplicates = self.possible_duplicates(form)
            if duplicates:
                return self.render_to_response(
                    self.get_context_data(form=form, possible_duplicates=duplicates)
                )
        return super().form_valid(form)

    def possible_duplicates(self, form) -> list[Student]:
        data = form.cleaned_data
        phones = {
            row.cleaned_data["phone"]
            for row in self.formset.forms
            if row.cleaned_data.get("phone") and not row.cleaned_data.get("DELETE")
        }
        candidates = Student.all_objects.filter(
            last_name__iexact=data["last_name"], first_name__iexact=data["first_name"]
        ).prefetch_related("contacts")
        return [
            other
            for other in candidates[:MAX_DUPLICATES]
            if same_person(
                phones,
                data.get("birth_date"),
                {contact.phone for contact in other.contacts.all()},
                other.birth_date,
            )
        ]


class StudentUpdateView(StudentSection, StudentFormMixin, WriteUpdateView):
    show_record_presence = True

    def get_cancel_url(self) -> str:
        return self.object.get_absolute_url()


class StudentArchiveView(StudentSection, ArchiveView):
    """Archived only when no other app refuses (an active enrollment: leave first)."""

    def archive_record(self, obj: Student) -> bool:
        return archive_student(obj, by=self.request.user)


class StudentTimelineView(StudentSection, ReadRequiredMixin, View):
    """HTMX endpoint for filtering and paginating a student's timeline."""

    def get(self, request: HttpRequest, pk: int) -> HttpResponse:
        student = get_object_or_404(
            self.scope_queryset(Student.all_objects.all(), request.user), pk=pk
        )
        kind = request.GET.get("kind", "").strip()
        before_raw = request.GET.get("before", "").strip()
        before: datetime.datetime | None = None
        if before_raw:
            try:
                before = datetime.datetime.fromisoformat(before_raw)
            except ValueError:
                return HttpResponseBadRequest(headers={"HX-Reswap": "none"})
            if timezone.is_naive(before):
                before = timezone.make_aware(before, timezone.get_current_timezone())

        region = timeline_context(student, request.user, kind=kind, before=before)
        template = (
            "students/_timeline_items.html"
            if before is not None
            else "students/_timeline_body.html"
        )
        # ``appended``: a "Load more" page, whose first day takes the focus.
        return render(request, template, {"region": region, "appended": before is not None})
