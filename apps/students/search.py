"""The student search box: name words and any contact phone, however typed."""

from __future__ import annotations

from functools import reduce
from operator import or_

from django.db.models import Q
from django.shortcuts import render

from .forms import student_choice_label
from .phones import phone_search_variants
from .policy import can_see_contacts, visible_students

NAME_FIELDS = ("last_name", "first_name", "middle_name")
MIN_PHONE_SEARCH_DIGITS = 3


def student_search_condition(term: str, *, by_phone: bool) -> Q:
    """Students whose name contains every word of ``term``, or (``by_phone``)
    who have a (not archived) contact whose number contains the digits of ``term``.

    ``"Иванов Иван"`` matches by name; ``"93 485"``, ``"+998 93 485-60-80"``
    and ``"934856080"`` match by phone. The condition joins contacts, so the
    caller de-duplicates (``FilteredListView`` does). ``by_phone`` is
    required: a caller must decide whether the reader may see phones
    (``policy.can_see_contacts``); ``False`` searches names only.
    """
    by_name = Q()
    for word in term.split():
        by_name &= reduce(or_, (Q(**{f"{field}__icontains": word}) for field in NAME_FIELDS))
    if not by_phone:
        return by_name
    variants = [d for d in phone_search_variants(term) if len(d) >= MIN_PHONE_SEARCH_DIGITS]
    if not variants:
        return by_name
    phone_match = Q(
        reduce(or_, (Q(contacts__phone__contains=digits) for digits in variants)),
        contacts__archived_at__isnull=True,
    )
    return by_name | phone_match


def scoped_student_search(queryset, user, term: str, *, by_phone: bool | None = None):
    """``queryset`` scoped to ``user``, narrowed by ``term``, in list order.

    The one shape of a student search box (enrollment, catch-up, application):
    name words always, phone digits when ``by_phone`` (default: the reader may
    see contacts). The condition joins contacts, so rows are de-duplicated.
    """
    students = visible_students(queryset, user)
    if term:
        if by_phone is None:
            by_phone = can_see_contacts(user)
        students = students.filter(student_search_condition(term, by_phone=by_phone)).distinct()
    return students.order_by("last_name", "first_name", "pk")


def render_picker_results(request, students):
    """Return a small set of active choices from an already scoped queryset."""
    term = request.GET.get("picker_q", "").strip()
    if 0 < len(term) <= 100:
        students = students.filter(
            student_search_condition(term, by_phone=can_see_contacts(request.user)),
            archived_at__isnull=True,
        ).distinct()
        choices = [(student.pk, student_choice_label(student)) for student in students[:15]]
    else:
        choices = []
    response = render(request, "components/student_picker_results.html", {"choices": choices})
    response["Cache-Control"] = "private, no-store"
    return response
