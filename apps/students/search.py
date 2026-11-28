"""The student search box: name words and any contact phone, however typed."""

from __future__ import annotations

from functools import reduce
from operator import or_

from django.db.models import Q

from .phones import phone_search_variants

NAME_FIELDS = ("last_name", "first_name", "middle_name")
MIN_PHONE_SEARCH_DIGITS = 3


def student_search_condition(term: str) -> Q:
    """Students whose name contains every word of ``term``, or who have a
    (not archived) contact whose number contains the digits of ``term``.

    ``"Иванов Иван"`` matches by name; ``"93 485"``, ``"+998 93 485-60-80"``
    and ``"934856080"`` match by phone. The condition joins contacts, so the
    caller de-duplicates (``FilteredListView`` does).
    """
    by_name = Q()
    for word in term.split():
        by_name &= reduce(or_, (Q(**{f"{field}__icontains": word}) for field in NAME_FIELDS))
    variants = [d for d in phone_search_variants(term) if len(d) >= MIN_PHONE_SEARCH_DIGITS]
    if not variants:
        return by_name
    by_phone = Q(
        reduce(or_, (Q(contacts__phone__contains=digits) for digits in variants)),
        contacts__archived_at__isnull=True,
    )
    return by_name | by_phone
