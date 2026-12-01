"""Changes to contracts that must not race (SPEC §5.10).

Every function runs in one transaction and locks the rows its rules depend on
in the project's one lock order (``plans/CONVENTIONS.md``, «Сервисы и
блокировки»): **student → contract** (contracts depend on nothing else; the
number only names enrollments):

* ``create_contract``: the student, then the contract being made. The student
  must not be archived, and the number must be on one of the student's
  *active* enrollments (checked under the student's lock): that is what links
  the contract to the groups it covers.
* ``update_contract``: the student, then the contract. The number is not
  changed here: it is the identity of the contract.
* ``archive_contract`` / ``restore_contract``: the student, then the contract.
  Cancelling needs a reason, kept on the row; an administrator restores it,
  which clears the reason.

Refusals are ``ValidationError`` keyed by the model field they are about
(``number``, ``signed_on``, ``terminated_on``, ``scan``,
``archive_reason``), or without a key when they are about the record as a
whole (a contract cancelled meanwhile). History rows are attributed to ``by``.

A replaced scan: the old file is deleted only after the transaction commits
(``transaction.on_commit``); when the save fails or rolls back, the file that
was just uploaded is deleted instead, so no orphan stays on the disk.
"""

from __future__ import annotations

import datetime
from functools import partial
from typing import NamedTuple

from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models.fields.files import FieldFile
from django.utils.translation import gettext as _

from apps.core.versions import EditVersion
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
    written: list[str] = []
    try:
        with transaction.atomic():
            locked = _lock_student(student.pk)
            if locked.is_archived:
                raise ValidationError(_("The student is archived: no contract can be drawn up."))
            if (
                not Enrollment.objects.active()
                .filter(student=locked, contract_number__iexact=number)
                .exists()
            ):
                raise ValidationError(
                    {"number": _("No active enrollment of the student has this contract number.")}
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
            _save(contract, by, written)
    except BaseException:
        _delete_files(written)
        raise
    return contract


def update_contract(
    contract: Contract, *, terms: ContractTerms, by: Actor, version: EditVersion | None = None
) -> Contract:
    """Change the status, dates, comment and scan of a live contract.

    The number stays as it is. A file that is already stored (a form hands
    back the current one when nothing is uploaded) is not a new scan: the old
    scan stays. Locks: the student, the contract.
    """
    written: list[str] = []
    try:
        with transaction.atomic():
            _lock_student(_stored_student(Contract.all_objects, contract))
            locked = _lock_live(contract, version=version)
            locked.status = terms.status
            locked.signed_on = terms.signed_on
            locked.terminated_on = terms.terminated_on
            locked.comment = terms.comment
            replaced = ""
            if terms.scan and not _is_stored(terms.scan):
                replaced = locked.scan.name
                locked.scan = terms.scan
            locked.full_clean()
            _save(locked, by, written)
            if replaced and replaced != locked.scan.name:
                transaction.on_commit(partial(_delete_files, [replaced]))
    except BaseException:
        _delete_files(written)
        raise
    return locked


def archive_contract(
    contract: Contract, *, reason: str, by: Actor, version: EditVersion | None = None
) -> Contract:
    """Cancel a contract made by mistake: archive it with ``reason``.

    An administrator can restore it. Locks: the student, the contract.
    """
    reason = _required_archive_reason(reason)
    with transaction.atomic():
        _lock_student(_stored_student(Contract.all_objects, contract))
        locked = _lock_live(contract, version=version)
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


def _save(contract: Contract, by: Actor, written: list[str]) -> None:
    """Save the row; a scan uploaded by this save is noted in ``written`` so
    the caller can delete the file if the transaction does not commit."""
    uploaded = bool(contract.scan) and not contract.scan._committed
    try:
        contract.save_as(by)
    finally:
        if uploaded and contract.scan._committed:
            written.append(contract.scan.name)


def _is_stored(scan: object) -> bool:
    """A file already kept by the storage (a form hands back the current one),
    as opposed to a file just uploaded."""
    return isinstance(scan, FieldFile) and scan._committed


def _delete_files(names: list[str]) -> None:
    storage = Contract._meta.get_field("scan").storage
    for name in names:
        storage.delete(name)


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


def _lock_live(contract: Contract, *, version: EditVersion | None) -> Contract:
    """The contract under its lock; a refusal when it was cancelled meanwhile."""
    locked = Contract.all_objects.select_for_update().filter(pk=contract.pk).first()
    if locked is not None and version is not None:
        version.check(locked)
    if locked is None or locked.is_archived:
        raise ValidationError(_("The contract is already cancelled."))
    return locked
