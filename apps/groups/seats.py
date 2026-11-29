"""Occupied seats of groups: active, not archived enrollments.

Screens read ``group.enrolled_count`` from querysets passed through
``with_enrolled_count`` and render it with ``seats_label`` / ``is_full``.
The count is a correlated subquery, so joins the list adds (search,
filters) cannot inflate it. ``count_enrolled`` asks the database directly;
the enrollment services call it with the group row locked.
"""

from __future__ import annotations

from django.db.models import Count, F, IntegerField, OuterRef, QuerySet, Subquery
from django.db.models.functions import Coalesce

from .models import Enrollment


def with_enrolled_count(queryset: QuerySet) -> QuerySet:
    """Annotate each group with ``enrolled_count`` (its active students)."""
    per_group = (
        Enrollment.objects.active()
        .filter(group=OuterRef("pk"))
        .order_by()
        .values("group")
        .annotate(total=Count("pk"))
        .values("total")
    )
    return queryset.annotate(
        enrolled_count=Coalesce(Subquery(per_group, output_field=IntegerField()), 0)
    )


def with_free_seats(queryset: QuerySet) -> QuerySet:
    """Groups that still have a free seat (annotated with ``enrolled_count``)."""
    return with_enrolled_count(queryset).filter(enrolled_count__lt=F("capacity"))


def count_enrolled(group) -> int:
    return Enrollment.objects.active().filter(group=group).count()


def is_full(group) -> bool:
    """No free seat left (needs ``enrolled_count``)."""
    return group.enrolled_count >= group.capacity


def seats_label(group) -> str:
    """``8/12``: enrolled students / seats."""
    return f"{group.enrolled_count}/{group.capacity}"
