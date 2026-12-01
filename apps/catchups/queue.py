"""The queue of absences waiting for a catch-up (SPEC §5.7).

One place builds the queue: «not present» / «excused» marks on a lesson that
still takes place, by an active enrollment, with no live catch-up yet. The
branch and group filters narrow the enrollment's group. The «no live catch-up»
part is one subquery, so the number of queries does not grow with the rows.
"""

from __future__ import annotations

from django.db.models import QuerySet

from apps.attendance.models import Attendance, AttendanceStatus, LessonStatus, effective_date_expr
from apps.groups.models import EnrollmentStatus
from apps.students.models import Student

from .models import CatchUp, CatchUpStatus

# A catch-up neither cancelled nor archived still holds its absences.
_LIVE_STATUSES = (CatchUpStatus.PLANNED, CatchUpStatus.DONE, CatchUpStatus.NO_SHOW)


def claimed_absences() -> QuerySet:
    """The attendance marks a live catch-up already makes up for (one query).

    ``missed__isnull=False`` keeps the marks of a catch-up with no absences (a
    student falling behind) out of the result: their M2M row is ``NULL``, and a
    ``NULL`` in the subquery would make ``NOT IN`` empty the whole queue.
    """
    return CatchUp.objects.filter(status__in=_LIVE_STATUSES, missed__isnull=False).values("missed")


def absence_queue(*, branch=None, group=None) -> QuerySet:
    """Absences waiting for a catch-up (branch / group are primary keys or ``None``).

    A mark qualifies when it is «not present» or «excused», its lesson still
    takes place (not cancelled, not archived), its enrollment is active, and
    no live catch-up has claimed it. ``select_related`` keeps the list's
    queries constant; the rows come out ordered by the lesson's actual date
    (``effective_on``), so a rescheduled lesson sits where it now takes place.
    """
    live_lessons = (LessonStatus.PLANNED, LessonStatus.RESCHEDULED)
    queryset = (
        Attendance.objects.filter(
            status__in=(AttendanceStatus.ABSENT, AttendanceStatus.EXCUSED),
            lesson__archived_at__isnull=True,
            lesson__status__in=live_lessons,
            enrollment__status=EnrollmentStatus.ACTIVE,
            enrollment__archived_at__isnull=True,
        )
        .exclude(pk__in=claimed_absences())
        .annotate(effective_on=effective_date_expr("lesson__"))
        .select_related(
            "lesson",
            "enrollment__student",
            "enrollment__group__teacher",
            "enrollment__group__level",
        )
        .order_by("effective_on", "pk")
    )
    if branch is not None:
        queryset = queryset.filter(enrollment__group__room__branch=branch)
    if group is not None:
        queryset = queryset.filter(enrollment__group=group)
    return queryset


def available_absences(student: Student) -> QuerySet:
    """The absences of ``student`` still waiting for a catch-up (for the form
    and the student card region), by the lesson's actual date."""
    return absence_queue().filter(enrollment__student=student)
