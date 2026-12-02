"""Students in the quick search (Ctrl+K, ``apps.ui.search``): by name, and by
phone for who may see contacts — the same rules as the student list."""

from __future__ import annotations

from django.utils.translation import gettext as _

from apps.ui.search import SearchHit

from .models import Student
from .policy import can_see_contacts, visible_students
from .search import student_search_condition


def search_students(user, term: str, limit: int) -> list[SearchHit]:
    matching = Student.objects.filter(
        pk__in=Student.objects.filter(
            student_search_condition(term, by_phone=can_see_contacts(user))
        ).values("pk")
    )
    students = visible_students(matching, user).order_by("last_name", "first_name", "pk")[:limit]
    return [
        SearchHit(
            title=student.full_name,
            url=student.get_absolute_url(),
            subtitle=_("Studied before") if student.studied_before else "",
        )
        for student in students
    ]
