"""Application screens (SPEC §5.3): the waiting list, the card with the
matching groups, the form with test results, and enrolling from the card.

A top-level section («Applications» in the header). Administrators, managers
and supporters read it; administrators and managers create, change and enroll;
only administrators restore an archived application. A teacher has no access
at all (403 on every screen). Phones of the student are shown only to who sees
contacts (``policy.can_see_phones``).

The «Enroll» button of the matching table opens the usual enrollment screen
(``groups:group_enroll``) with the student put in and ``?next=`` back to the
card. The waitlist's enrollment hook (``apps.waitlist.hooks``) then marks the
application enrolled; ``apps.groups`` does not import this app.
"""

from __future__ import annotations

from typing import Any

from django.db.models import Model, Q, QuerySet
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.catalog.choices import branch_choices, direction_choices
from apps.comments.host import CommentFeedMixin
from apps.students.models import Student
from apps.students.policy import visible_students
from apps.students.search import student_search_condition
from apps.ui.forms import selectable
from apps.ui.listing import Column, ListFilter
from apps.ui.views import (
    ArchivableDetailView,
    ArchivableListView,
    ArchiveView,
    InlineFormsetMixin,
    RestoreView,
    ScreenMixin,
    SectionAccessMixin,
    WriteCreateView,
    WriteUpdateView,
    safe_next_url,
)

from . import realtime, services
from .forms import ApplicationForm, TestScoreFormSet
from .models import ACTIVE_STATUSES, Application, ApplicationStatus, TestScore
from .policy import (
    RESTORE_ROLES,
    WAITLIST_ROLES,
    WAITLIST_WRITE_ROLES,
    can_see_phones,
)
from .tables import matching_rows

# The cell links the number (tap-to-call on a phone); ``value`` stays plain text.
LIST_PHONE = Column(
    label=_("Phone"),
    value=lambda a: _student_phone(a),
    nowrap=True,
    template_name="waitlist/phone_cell.html",
)


def _student_phone(application: Application) -> str:
    contact = application.student.primary_contact  # prefetched in the list
    return contact.phone_display if contact else "—"


def _status_style(application: Application) -> str:
    """A refusal is the one status worth a warning colour."""
    return "badge-alert" if application.status == ApplicationStatus.DECLINED else ""


def _contact_due(user) -> list[tuple[str, str]]:
    return [("due", _("Due today or earlier"))]


class ApplicationSection(SectionAccessMixin, ScreenMixin):
    """Shared by every waitlist screen; ``archivable_urls`` checks they agree."""

    model = Application
    section_key = "waitlist"
    url_prefix = "waitlist:application"
    read_roles = WAITLIST_ROLES
    write_roles = WAITLIST_WRITE_ROLES
    restore_roles = RESTORE_ROLES
    # The list and the board (task 21) are two tabs of the section.
    section_tabs = "waitlist/tabs.html"


class ApplicationListView(ApplicationSection, ArchivableListView):
    nav_key = "list"
    live_fragments = {"live-list": "ui/list_rows.html"}
    select_related = ("student", "direction", "level", "branch", "enrollment")
    prefetch_related = ("scores", "student__contacts")
    search_fields = (
        "student__last_name",
        "student__first_name",
        "student__middle_name",
        "direction__name",
        "level__name",
    )
    filters = (
        ListFilter(
            param="status",
            label=_("Status"),
            lookup="status",
            choices=lambda user: ApplicationStatus.choices,
        ),
        ListFilter(
            param="direction", label=_("Direction"), lookup="direction", choices=direction_choices
        ),
        ListFilter(param="branch", label=_("Branch"), lookup="branch", choices=branch_choices),
        ListFilter(
            param="contact",
            label=_("Contact after"),
            lookup=lambda value: Q(
                contact_after__isnull=False, contact_after__lte=timezone.localdate()
            ),
            choices=_contact_due,
        ),
    )
    columns = (
        Column(
            label=_("Student"),
            value=lambda a: a.student.full_name,
            sort="student__last_name",
            link=Application.get_absolute_url,
        ),
        Column(
            label=_("Direction · level"),
            value=lambda a: a.direction_level_label,
            sort="direction__name",
        ),
        Column(label=_("Preferences"), value=lambda a: a.preferences_label),
        LIST_PHONE,
        Column(label=_("Test results"), value=lambda a: a.scores_label),
        Column(
            label=_("Status"),
            value=lambda a: "",
            badge=lambda a: a.get_status_display(),
            badge_style=_status_style,
            sort="status",
        ),
        Column(label=_("Date"), value=lambda a: f"{a.created_at:%d.%m.%Y}", sort="created_at"),
    )
    empty_text = _("No applications yet.")

    def get_base_queryset(self) -> QuerySet:
        """By default the list shows the applications still being worked on.

        Asking for the due call-backs (``?contact=``) is a request about the
        postponed ones too, so it drops the default status restriction.
        """
        queryset = super().get_base_queryset()
        chosen = self.request.GET
        if chosen.get("status") or chosen.get("contact") or self.show_archived():
            return queryset
        return queryset.filter(status__in=ACTIVE_STATUSES)

    def get_columns(self) -> tuple[Column, ...]:
        if can_see_phones(self.request.user):
            return self.columns
        return tuple(column for column in self.columns if column is not LIST_PHONE)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["realtime_list_topic"] = realtime.LIST_TOPIC
        return context


class ApplicationDetailView(ApplicationSection, CommentFeedMixin, ArchivableDetailView):
    """The card: details, test results, matching groups, comments, history."""

    template_name = "waitlist/application_detail.html"
    comment_roles = WAITLIST_WRITE_ROLES
    show_record_presence = True
    live_fragments = {
        "application-details": "waitlist/application_details_fragment.html",
        "application-matching": "waitlist/application_matching_fragment.html",
    }

    def get_queryset(self) -> QuerySet:
        return (
            super()
            .get_queryset()
            .select_related(
                "student",
                "direction",
                "level",
                "branch",
                "enrollment__group",
                "enrollment__group__room",
            )
            .prefetch_related("scores", "student__contacts")
        )

    def get_history_records(self) -> list[Model]:
        return [
            *super().get_history_records(),
            *TestScore.all_objects.filter(application=self.object),
        ]

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        application = self.object
        user = self.request.user
        can_change = self.can_write(user)
        target = self.live_target()
        if target in (None, "application-matching"):
            show_matching = application.is_active and not application.is_archived
            context.update(
                matching_topic=realtime.MATCHING_TOPIC,
                show_matching=show_matching,
                matches=matching_rows(application, can_change=can_change) if show_matching else [],
                can_change=can_change,
            )
        if target == "application-matching":
            return context
        show_contacts = can_see_phones(user)
        context.update(
            scores=list(application.scores.all()),
            show_contacts=show_contacts,
            contacts=list(application.student.contacts.all()) if show_contacts else [],
            enrolled_group=(
                application.enrollment.group if application.enrollment_id is not None else None
            ),
        )
        return context


class ApplicationFormMixin(InlineFormsetMixin):
    """The application form plus its inline test results."""

    template_name = "waitlist/application_form.html"
    formset_class = TestScoreFormSet

    def get_success_url(self) -> str:
        return self.object.get_absolute_url()

    def get_cancel_url(self) -> str:
        if self.object is not None:
            return self.object.get_absolute_url()
        return safe_next_url(self.request, self.request.GET.get("next")) or self.get_list_url()

    def get_search_term(self) -> str:
        return self.request.GET.get("q", "").strip()

    def student_choices(self) -> QuerySet:
        """Students the reader may reach, narrowed by the search box, plus the current one."""
        user = self.request.user
        students = visible_students(Student.objects.all(), user)
        term = self.get_search_term()
        if term:
            students = students.filter(
                student_search_condition(term, by_phone=can_see_phones(user))
            ).distinct()
        current = getattr(getattr(self, "object", None), "student_id", None)
        return selectable(students.order_by("last_name", "first_name", "pk"), [current])

    def get_form_kwargs(self) -> dict[str, Any]:
        return {**super().get_form_kwargs(), "students": self.student_choices()}

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        search = self.get_search_term()
        context.update(
            search=search,
            has_matches=bool(search) and context["form"].fields["student"].queryset.exists(),
            reset_url=self.request.path,
        )
        return context

    def save_forms(self, form: ApplicationForm) -> Application:
        application = services.save_application(form.save(commit=False), by=self.request.user)
        self.formset.instance = application
        self.formset.save()
        return application


class ApplicationCreateView(ApplicationSection, ApplicationFormMixin, WriteCreateView):
    form_class = ApplicationForm

    def get_initial(self) -> dict[str, Any]:
        initial: dict[str, Any] = {"status": ApplicationStatus.NEW}
        raw_student = self.request.GET.get("student", "")
        try:
            student_pk = int(raw_student)
        except (TypeError, ValueError):
            student_pk = None
        if student_pk and self.student_choices().filter(pk=student_pk).exists():
            initial["student"] = student_pk
        return initial


class ApplicationUpdateView(ApplicationSection, ApplicationFormMixin, WriteUpdateView):
    form_class = ApplicationForm
    show_record_presence = True


class ApplicationArchiveView(ApplicationSection, ArchiveView):
    def archive_record(self, obj: Application) -> bool:
        return services.archive_application(obj, by=self.request.user)


class ApplicationRestoreView(ApplicationSection, RestoreView):
    def restore_record(self, obj: Application) -> bool:
        return services.restore_application(obj, by=self.request.user)
