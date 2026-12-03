"""The «Groups» region the groups app adds to the student card
(registered in ``GroupsConfig.ready``; the students app does not import groups)."""

from __future__ import annotations

from django.contrib.auth.base_user import AbstractBaseUser
from django.urls import reverse

from apps.accounts.roles import Role, can_act_as
from apps.students.models import Student
from apps.ui.card_regions import RegionContent

from .enrollment_table import student_enrollments, student_enrollments_table
from .policy import history_withheld_fields


def student_groups_region(student: Student, user: AbstractBaseUser) -> RegionContent:
    """The student's groups the reader may see, and those enrollments' history
    (archived ones too), without the fields the reader may not see.

    Who may change groups (``GroupSection.write_roles``) also gets the row
    actions and «Enroll in a group»; an archived student is enrolled nowhere,
    so the button is left out for them.
    """
    can_change = can_act_as(user, Role.ADMIN, Role.MANAGER)
    enroll_url = (
        reverse("groups:student_enroll", args=[student.pk])
        if can_change and not student.is_archived
        else None
    )
    return RegionContent(
        context={
            "table": student_enrollments_table(student, user, can_change=can_change),
            "enroll_url": enroll_url,
        },
        history_records=list(student_enrollments(student, user, include_archived=True)),
        withheld_fields=history_withheld_fields(user),
    )
