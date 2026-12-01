"""What the student card's «Contracts» region shows: the contracts of the
student and the numbers still without one. A fixed number of queries, whatever
the number of rows.

Row actions are ``apps.ui.listing.RowAction`` pairs for
``components/row_actions.html``, with their URLs from ``links``; only the
actions the reader may take are listed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

from apps.groups.models import Enrollment
from apps.students.models import Student
from apps.ui.listing import RowAction

from . import links
from .models import Contract

Action = tuple[RowAction, str]


def _cancel(url: str) -> Action:
    label = pgettext_lazy("contract row action", "Cancel")
    return RowAction(label=label, url_for=lambda _row: url, style="btn btn-danger"), url


def _restore(url: str) -> Action:
    action = RowAction(
        label=_("Restore"),
        url_for=lambda _row: url,
        method="post",
        confirm=_("Restore this contract? It becomes live again."),
    )
    return action, url


def _actions(contract: Contract, *, can_change: bool, can_restore: bool) -> list[Action]:
    if contract.is_archived:
        return [_restore(links.restore_url(contract.pk))] if can_restore else []
    if not can_change:
        return []
    edit = RowAction(label=_("Edit"), url_for=lambda c: links.update_url(c.pk))
    return [
        (edit, edit.url(contract)),
        _cancel(links.archive_url(contract.pk)),
    ]


@dataclass
class StudentContracts:
    rows: list[dict[str, Any]] = field(default_factory=list)
    # Numbers of active enrollments with no live contract yet: «Draw up».
    missing: list[dict[str, str]] = field(default_factory=list)
    has_actions: bool = False


def student_contracts(student: Student, *, can_change: bool, can_restore: bool) -> StudentContracts:
    """The student's contracts (cancelled ones too, muted) and the numbers
    that still need one, both from the student's active enrollments."""
    contracts = list(Contract.all_objects.filter(student=student).order_by("number", "pk"))
    contracted = {contract.number.upper() for contract in contracts if not contract.is_archived}
    numbers = sorted(
        {
            number.strip().upper()
            for number in Enrollment.objects.active()
            .filter(student=student)
            .values_list("contract_number", flat=True)
            if number and number.strip()
        }
    )
    return StudentContracts(
        rows=[
            {
                "contract": contract,
                "scan_url": links.scan_url(contract.pk) if contract.scan else None,
                "actions": _actions(contract, can_change=can_change, can_restore=can_restore),
            }
            for contract in contracts
        ],
        missing=[
            {
                "number": number,
                "url": links.create_url(student.pk, number, next_url=student.get_absolute_url()),
            }
            for number in numbers
            if number not in contracted
        ],
        has_actions=can_change or can_restore,
    )
