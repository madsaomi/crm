"""The «Catch-ups» region of the student card, registered by
``CatchUpsConfig.ready``. It lists the student's absences still without a
catch-up, and their catch-ups (cancelled and archived ones too), whose changes
join the card's history."""

from __future__ import annotations

from django.contrib.auth.base_user import AbstractBaseUser

from apps.students.models import Student
from apps.ui.card_regions import RegionContent

from . import links, queue
from .models import CatchUp
from .policy import (
    can_change_catchups,
    can_restore_catchups,
    can_see_catchups,
    history_withheld_fields,
)
from .realtime import student_topic
from .tables import actions_for


def student_catchups_region(student: Student, user: AbstractBaseUser) -> RegionContent | None:
    if not can_see_catchups(user):
        return None
    can_change = can_change_catchups(user)
    can_restore = can_restore_catchups(user)
    absences = list(queue.available_absences(student))
    catchups = list(
        CatchUp.all_objects.filter(student=student)
        .prefetch_related("missed__lesson", "room__branch", "supporter")
        .order_by("-date", "-pk")
    )
    rows = [
        {
            "catchup": catchup,
            "actions": actions_for(catchup, can_change=can_change, can_restore=can_restore),
        }
        for catchup in catchups
    ]
    return RegionContent(
        context={
            "absences": absences,
            "rows": rows,
            "can_change": can_change,
            "create_url": links.create_url(student.pk) if can_change else None,
            "next": student.get_absolute_url(),
            "topic": student_topic(student.pk),
        },
        history_records=catchups,
        withheld_fields=history_withheld_fields(user),
    )
