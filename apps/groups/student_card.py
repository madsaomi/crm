"""The «Groups» region the groups app adds to the student card
(registered in ``GroupsConfig.ready``; the students app does not import groups)."""

from __future__ import annotations

from django.contrib.auth.base_user import AbstractBaseUser

from apps.students.models import Student
from apps.ui.card_regions import RegionContent

from .enrollment_table import student_enrollments, student_enrollments_table
from .policy import history_withheld_fields


def student_groups_region(student: Student, user: AbstractBaseUser) -> RegionContent:
    """The student's groups the reader may see, and those enrollments' history
    (archived ones too), without the fields the reader may not see."""
    return RegionContent(
        context={"table": student_enrollments_table(student, user)},
        history_records=list(student_enrollments(student, user, include_archived=True)),
        withheld_fields=history_withheld_fields(user),
    )
