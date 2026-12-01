"""Changes to contracts that must not race (SPEC §5.10).

Every function runs in one transaction and locks the rows its rules depend on
in the project's one lock order (``plans/CONVENTIONS.md``, «Сервисы и
блокировки»): **student → contract** (contracts depend on nothing else; the
number only names enrollments):

* ``create_contract``: the student, then the contract being made. The number
  must already be on one of the student's enrollments: that is what links the
  contract to the groups it covers.
* ``update_contract``: the student, then the contract. The number is not
  changed here: it is the identity of the contract.
* ``archive_contract`` / ``restore_contract``: the student, then the contract.
  Cancelling needs a reason, kept on the row; an administrator restores it,
  which clears the reason.

Refusals are ``ValidationError`` keyed by the model field they are about
(``number``, ``signed_on``, ``terminated_on``, ``scan``,
``archive_reason``), or without a key when they are about the record as a
whole (a contract cancelled meanwhile). History rows are attributed to ``by``.
"""

from __future__ import annotations

import datetime
from typing import NamedTuple

from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext as _

from apps.groups.models import Enrollment
from apps.students.models import Student

from .models import Contract, ContractStatus

Actor = AbstractBaseUser | None


class ContractTerms(NamedTuple):
    """The editable fields of a contract (the number is its identity)."""

    status: str
    signed_on: datetime.date | None
    terminated_on: datetime.date | None
    comment: str
    scan: object | None


def create_contract(
    student: Student,
    *,
    number: str,
    status: ContractStatus | str,
    signed_on: datetime.date | None = None,
    terminated_on: datetime.date | None = None,
    comment: str = "",
    scan: object | None = None,
    by: Actor,
) -> Contract:
    """Draw up the contract ``number`` of ``student``.

    The number must be on one of the student's enrollments (its transfer chain
    keeps the number). Locks: the student, the new contract.
    """
    number = (number or "").strip().upper()
    with transaction.atomic():
        locked = _lock_student(student.pk)
        if not Enrollment.objects.filter(student=locked, contract_number__iexact=number).exists():
            raise ValidationError(
                {"number": _("No enrollment of the student has this contract number.")}
            )
        contract = Contract(
            student=locked,
            number=number,
            status=status,
            signed_on=signed_on,
            terminated_on=terminated_on,
            comment=comment,
            scan=scan,
        )
        contract.full_clean()
        contract.save_as(by)
    return contract


def update_contract(contract: Contract, *, terms: ContractTerms, by: Actor) -> Contract:
    """Change the status, dates, comment and scan of a live contract.

    The number stays as it is. Locks: the student, the contract.
    """
    with transaction.atomic():
        _lock_student(_stored_student(Contract.all_objects, contract))
        locked = _lock_live(contract)
        locked.status = terms.status
        locked.signed_on = terms.signed_on
        locked.terminated_on = terms.terminated_on
        locked.comment = terms.comment
        if terms.scan is not None:  # no new file: the old scan stays
            locked.scan = terms.scan
        locked.full_clean()
        locked.save_as(by)
    return locked


def archive_contract(contract: Contract, *, reason: str, by: Actor) -> Contract:
    """Cancel a contract made by mistake: archive it with ``reason``.

    An administrator can restore it. Locks: the student, the contract.
    """
    reason = _required_archive_reason(reason)
    with transaction.atomic():
        _lock_student(_stored_student(Contract.all_objects, contract))
        locked = _lock_live(contract)
        locked.archive_reason = reason
        locked.archive(by=by)
    return locked


def restore_contract(contract: Contract, *, by: Actor) -> bool:
    """Bring a cancelled contract back (administrators, SPEC §6.1); its
    ``archive_reason`` is cleared. Locks: the student, the contract."""
    with transaction.atomic():
        _lock_student(_stored_student(Contract.all_objects, contract))
        locked = Contract.all_objects.select_for_update().get(pk=contract.pk)
        if not locked.is_archived:
            return False
        reason = locked.archive_reason
        locked.archive_reason = ""
        try:
            return locked.restore(by=by)
        except ValidationError:
            locked.archive_reason = reason
            raise


# --- helpers ----------------------------------------------------------------


def _required_archive_reason(reason: str) -> str:
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"archive_reason": _("Say why it is cancelled.")})
    return reason


def _stored_student(contracts, contract: Contract) -> int:
    """The student of the stored contract; a refusal when there is no such row."""
    student_id = contracts.filter(pk=contract.pk).values_list("student_id", flat=True).first()
    if student_id is None:
        raise ValidationError(_("The contract no longer exists."))
    return student_id


def _lock_student(pk: int) -> Student:
    return Student.all_objects.select_for_update().get(pk=pk)


def _lock_live(contract: Contract) -> Contract:
    """The contract under its lock; a refusal when it was cancelled meanwhile."""
    locked = Contract.objects.select_for_update().filter(pk=contract.pk).first()
    if locked is None:
        raise ValidationError(_("The contract is already cancelled."))
    return locked
