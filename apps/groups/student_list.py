"""The «Groups» column the groups app adds to the student list
(registered in ``GroupsConfig.ready``; the students app does not import groups)."""

from __future__ import annotations

from django.contrib.auth.base_user import AbstractBaseUser

from apps.students.models import Student

from .models import Enrollment
from .policy import visible_enrollments


def prepare_student_groups(students: list[Student], user: AbstractBaseUser) -> None:
    """Attach each student's visible active groups in one query for the list."""
    if not students:
        return
    enrollments = (
        visible_enrollments(Enrollment.objects.active(), user)
        .filter(student_id__in=[student.pk for student in students])
        .select_related("group__level")
        .order_by("group__start_time", "pk")
    )
    by_student: dict[int, list[dict[str, str]]] = {}
    for enrollment in enrollments:
        group = enrollment.group
        by_student.setdefault(enrollment.student_id, []).append(
            {
                "label": f"{group.level.name} · {group.slot_label}",
                "url": group.get_absolute_url(),
            }
        )
    for student in students:
        student.listed_groups = by_student.get(student.pk, [])


def student_groups_text(student: Student) -> str:
    """Plain-text summary of a student's listed groups (for Excel export)."""
    return ", ".join(item["label"] for item in getattr(student, "listed_groups", ())) or "—"
