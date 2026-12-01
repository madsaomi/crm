"""The 15% discount's condition: a second enrollment (SPEC §5.8).

The discount is set by hand; the CRM only hints that an enrollment qualifies
and warns when a 15% discount no longer does (the first course ended, the
sibling left). An enrollment qualifies when an earlier active enrollment
exists — of the same student (a second course) or of another student of the
same family (a second child). «Earlier» is by first lesson, then by record
number, so of two enrollments exactly one is the second.

``family_discount_notices`` answers for all enrollments of one student in a
single query, so a card costs the same whatever the number of courses.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal

from django.db.models import Q

from apps.groups.models import Enrollment

from .models import Discount, DiscountKind

Notice = Literal["hint", "warning"] | None


def _qualifying(enrollments: Sequence[Enrollment]) -> set[int]:
    """The pks of ``enrollments`` (one student's) that are a second enrollment."""
    active = [e for e in enrollments if e.is_active and not e.is_archived]
    if not active:
        return set()
    student = active[0].student
    people = Q(student_id=student.pk)
    if student.family_id is not None:
        people |= Q(student__family_id=student.family_id)
    keys = list(Enrollment.objects.active().filter(people).values_list("start_date", "pk"))
    return {
        e.pk for e in active if any(key < (e.start_date, e.pk) for key in keys if key[1] != e.pk)
    }


def family_discount_notices(
    enrollments: Sequence[Enrollment], discounts: Mapping[int, Discount]
) -> dict[int, Notice]:
    """For each enrollment of one student (pk → notice): ``"hint"`` when it
    qualifies and has no discount, ``"warning"`` when it has the 15% discount
    but no longer qualifies, else ``None``. One query."""
    qualifying = _qualifying(enrollments)
    notices: dict[int, Notice] = {}
    for enrollment in enrollments:
        discount = discounts.get(enrollment.pk)
        qualifies = enrollment.pk in qualifying
        if discount is None:
            notices[enrollment.pk] = "hint" if qualifies else None
        elif discount.kind == DiscountKind.FAMILY and not qualifies:
            notices[enrollment.pk] = "warning"
        else:
            notices[enrollment.pk] = None
    return notices


def qualifies_for_family_discount(enrollment: Enrollment) -> bool:
    """Whether ``enrollment`` is a second one (see the module docstring)."""
    return enrollment.pk in _qualifying([enrollment])


def family_discount_notice(enrollment: Enrollment, discount: Discount | None) -> Notice:
    """``family_discount_notices`` for one enrollment."""
    discounts = {enrollment.pk: discount} if discount is not None else {}
    return family_discount_notices([enrollment], discounts)[enrollment.pk]
