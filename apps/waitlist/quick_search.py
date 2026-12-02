"""Applications in the quick search (Ctrl+K, ``apps.ui.search``): by the
student's name, for whoever reads the waiting list."""

from __future__ import annotations

from apps.students.models import Student
from apps.students.search import student_search_condition
from apps.ui.search import SearchHit

from .models import ACTIVE_STATUSES, Application


def search_applications(user, term: str, limit: int) -> list[SearchHit]:
    students = Student.objects.filter(student_search_condition(term, by_phone=False))
    applications = (
        Application.objects.filter(student__in=students.values("pk"))
        .select_related("student", "direction", "level")
        .order_by("-created_at", "pk")[: limit * 3]
    )
    # Applications still in work first, then the rest, newest first within each.
    ordered = sorted(applications, key=lambda a: a.status not in ACTIVE_STATUSES)[:limit]
    return [
        SearchHit(title=str(a), url=a.get_absolute_url(), subtitle=a.get_status_display())
        for a in ordered
    ]
