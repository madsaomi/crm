"""The enrollments table shown on a group card and on a student card.

The group card lists students and the student card lists groups.
Links point only at records the reader may open, and the row
actions ("Transfer", "Mark as left") are offered only to who may change
groups, on active enrollments of groups not in the archive. The contract
column is left out for who may not see contract numbers (teachers); the
group card's phone column, for who may not see contacts.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from django.db.models import QuerySet
from django.urls import reverse
from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _

from apps.students.models import Student
from apps.students.policy import can_see_contacts, visible_students
from apps.ui.listing import RowAction

from .models import Enrollment, Group
from .policy import can_see_contracts, visible_groups
from .roster import roster_columns_for

ENROLLMENT_RELATIONS = ("student", "group__teacher", "group__level")


def _transfer_url(enrollment: Enrollment) -> str:
    return reverse("groups:group_enrollment_transfer", args=[enrollment.group_id, enrollment.pk])


def _leave_url(enrollment: Enrollment) -> str:
    return reverse("groups:group_enrollment_leave", args=[enrollment.group_id, enrollment.pk])


def _changeable(enrollment: Enrollment, user) -> bool:
    return enrollment.is_active and not enrollment.group.is_archived


ENROLLMENT_ACTIONS = (
    RowAction(label=_("Transfer"), url_for=_transfer_url, visible=_changeable),
    RowAction(
        label=_("Mark as left"), url_for=_leave_url, style="btn btn-danger", visible=_changeable
    ),
)


@dataclass(frozen=True)
class EnrollmentRow:
    enrollment: Enrollment
    subject: str
    subject_url: str | None
    actions: list = field(default_factory=list)
    extras: tuple = ()  # values of the registered roster columns (apps.groups.roster)

    @property
    def muted(self) -> bool:
        return not self.enrollment.is_active


@dataclass(frozen=True)
class EnrollmentTable:
    subject_label: str | Promise
    rows: list[EnrollmentRow]
    next: str
    empty_text: str | Promise
    show_contract: bool
    has_actions: bool = False
    show_contacts: bool = False
    extra_columns: tuple = ()  # registered roster columns shown (apps.groups.roster)

    @property
    def roster_columns(self) -> int:
        """Columns of the group card's list: №, student, study, textbook, dates
        (with the status), and the optional phone, contract, money and actions."""
        return (
            5 + self.show_contacts + self.show_contract + self.has_actions + len(self.extra_columns)
        )

    @property
    def active_rows(self) -> list[EnrollmentRow]:
        return [row for row in self.rows if not row.muted]

    @property
    def former_rows(self) -> list[EnrollmentRow]:
        """Transferred and left students, listed under the current ones."""
        return [row for row in self.rows if row.muted]

    @property
    def student_roster_columns(self) -> int:
        """Columns of the student card's list: group, dates, status, and the
        optional contract, money and actions."""
        return 3 + self.show_contract + self.has_actions + len(self.extra_columns)


def _ordered(enrollments: QuerySet) -> list[Enrollment]:
    """Active enrollments first, then the closed ones, newest first within each."""
    rows = list(enrollments.select_related(*ENROLLMENT_RELATIONS))
    rows.sort(key=lambda e: e.start_date, reverse=True)
    rows.sort(key=lambda e: not e.is_active)
    return rows


def _by_name(enrollments: list[Enrollment]) -> list[Enrollment]:
    """Current students by name (as numbered on the sheet), then the former ones."""
    return sorted(
        enrollments,
        key=lambda e: (not e.is_active, e.student.full_name.casefold() if e.is_active else ""),
    )


def group_enrollments_table(group: Group, user, *, can_change: bool) -> EnrollmentTable:
    """The group card's students; ``can_change`` adds the row actions."""
    show_contacts = can_see_contacts(user)
    queryset = Enrollment.objects.filter(group=group)
    if show_contacts:
        queryset = queryset.prefetch_related("student__contacts")
    enrollments = _by_name(_ordered(queryset))
    readable = set(
        visible_students(
            Student.objects.filter(pk__in={e.student_id for e in enrollments}), user
        ).values_list("pk", flat=True)
    )
    actions = ENROLLMENT_ACTIONS if can_change else ()
    extra = roster_columns_for(group, enrollments, user)
    rows = [
        EnrollmentRow(
            enrollment=e,
            subject=e.student.full_name,
            subject_url=e.student.get_absolute_url() if e.student_id in readable else None,
            actions=[(a, a.url(e)) for a in actions if a.visible(e, user)],
            extras=tuple(values.get(e.pk) for _column, values in extra),
        )
        for e in enrollments
    ]
    return EnrollmentTable(
        subject_label=_("Student"),
        rows=rows,
        next=group.get_absolute_url(),
        empty_text=_("No students in this group yet."),
        show_contract=can_see_contracts(user),
        has_actions=any(row.actions for row in rows),
        show_contacts=show_contacts,
        extra_columns=tuple(column for column, _values in extra),
    )


def student_enrollments(student: Student, user, *, include_archived: bool) -> QuerySet:
    """The student's enrollments in groups ``user`` may see (a teacher: their own).

    The table shows the current ones (``include_archived=False``); the card's
    history covers archived ones too, under the same scope.
    """
    manager = Enrollment.all_objects if include_archived else Enrollment.objects
    groups = Group.all_objects if include_archived else Group.objects
    return manager.filter(student=student, group__in=visible_groups(groups.all(), user))


def student_enrollments_table(
    student: Student, user, *, can_change: bool = False
) -> EnrollmentTable:
    """The student card's groups; ``can_change`` adds the same row actions as
    the group card, so a call about quitting is handled without leaving the
    student (the action pages come back here through ``?next=``)."""
    enrollments = _ordered(student_enrollments(student, user, include_archived=False))
    extra = roster_columns_for(None, enrollments, user) if enrollments else []
    actions = ENROLLMENT_ACTIONS if can_change else ()
    rows = [
        EnrollmentRow(
            enrollment=e,
            subject=str(e.group),
            subject_url=e.group.get_absolute_url(),
            actions=[(a, a.url(e)) for a in actions if a.visible(e, user)],
            extras=tuple(values.get(e.pk) for _column, values in extra),
        )
        for e in enrollments
    ]
    return EnrollmentTable(
        subject_label=_("Group"),
        rows=rows,
        next=student.get_absolute_url(),
        empty_text=_("Not enrolled in any group yet."),
        show_contract=can_see_contracts(user),
        has_actions=any(row.actions for row in rows),
        extra_columns=tuple(column for column, _values in extra),
    )
