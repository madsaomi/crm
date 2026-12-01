"""The «Applications» region of the student card, registered by
``WaitlistConfig.ready``: the students app does not import the waitlist.

It is built only for who may read applications (administrators, managers and
supporters); a teacher gets ``None``, so no application reaches the card or
its history. Archived applications are left out of the list but stay in the
history.
"""

from __future__ import annotations

from django.contrib.auth.base_user import AbstractBaseUser

from apps.students.models import Student
from apps.ui.card_regions import RegionContent

from . import links
from .models import Application, TestScore
from .policy import can_see_waitlist


def student_applications_region(student: Student, user: AbstractBaseUser) -> RegionContent | None:
    """The student's live applications and their changes (archived ones too)."""
    if not can_see_waitlist(user):
        return None
    applications = list(
        Application.objects.filter(student=student)
        .select_related("direction", "level", "branch", "enrollment")
        .prefetch_related("scores")
    )
    return RegionContent(
        context={
            "applications": applications,
            "create_url": links.create_url(student.pk, next_url=student.get_absolute_url()),
        },
        history_records=[
            *Application.all_objects.filter(student=student),
            *TestScore.all_objects.filter(application__student=student),
        ],
    )
