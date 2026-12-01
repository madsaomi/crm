"""The «Contracts» region of the student card, registered by ``ContractsConfig.ready``.

It is built only for who may see contracts (``policy.can_see_contracts``): for
a teacher or a supporter ``build`` returns ``None``, so no number, no status
and no scan reach the card or its history.
"""

from __future__ import annotations

from django.contrib.auth.base_user import AbstractBaseUser

from apps.students.models import Student
from apps.ui.card_regions import RegionContent

from .models import Contract
from .policy import (
    can_change_contracts,
    can_restore_contracts,
    can_see_contracts,
    history_withheld_fields,
)
from .tables import student_contracts


def student_contracts_region(student: Student, user: AbstractBaseUser) -> RegionContent | None:
    """The student's contracts and the numbers still without one; their
    changes (cancelled rows too) join the card's history."""
    if not can_see_contracts(user):
        return None
    can_change = can_change_contracts(user)
    return RegionContent(
        context={
            "contracts": student_contracts(
                student,
                can_change=can_change,
                can_restore=can_restore_contracts(user),
            ),
            "can_change": can_change,
            "next": student.get_absolute_url(),
        },
        history_records=list(Contract.all_objects.filter(student=student)),
        withheld_fields=history_withheld_fields(user),
    )
