"""The 15% discount's condition: a second enrollment (SPEC §5.8).

The discount is set by hand; the CRM only hints that an enrollment qualifies
and warns when a 15% discount no longer does (the first course ended, the
sibling left). An enrollment qualifies when an earlier active enrollment
exists — of the same student (a second course) or of another student of the
same family (a second child). «Earlier» is by first lesson, then by record
number, so of two enrollments exactly one is the second.
"""

from __future__ import annotations

from django.db.models import Q

from apps.groups.models import Enrollment

from .models import Discount, DiscountKind


def qualifies_for_family_discount(enrollment: Enrollment) -> bool:
    """Whether ``enrollment`` is a second one (see the module docstring)."""
    if not enrollment.is_active or enrollment.is_archived:
        return False
    student = enrollment.student
    same_people = Q(student_id=student.pk)
    if student.family_id is not None:
        same_people |= Q(student__family_id=student.family_id)
    earlier = Q(start_date__lt=enrollment.start_date) | Q(
        start_date=enrollment.start_date, pk__lt=enrollment.pk
    )
    return (
        Enrollment.objects.active()
        .filter(same_people)
        .filter(earlier)
        .exclude(pk=enrollment.pk)
        .exists()
    )


def family_discount_notice(enrollment: Enrollment, discount: Discount | None) -> str | None:
    """``"hint"`` when the enrollment qualifies and has no discount, ``"warning"``
    when it has the 15% discount but no longer qualifies, else ``None``."""
    if discount is None:
        return "hint" if qualifies_for_family_discount(enrollment) else None
    if discount.kind == DiscountKind.FAMILY and not qualifies_for_family_discount(enrollment):
        return "warning"
    return None
