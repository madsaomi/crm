"""Changes to money that must not race (SPEC §5.8, §5.4.1).

Every function runs in one transaction and first locks the rows its rules
depend on, in the project's one lock order (``plans/CONVENTIONS.md``,
«Сервисы и блокировки»); each takes the ones it needs and skips the rest::

    enrollment → student → group → lesson → attendance → discount → charge
    → payment → booking → room → teacher

A set of rows of one type is locked in ``pk`` order, the whole set before
the next type (never enrollment by enrollment).

* ``charge_month``: the group's enrollments, their students, the group (not
  archived), then the month's discounts and charges. Creates the charges
  that do not exist yet; existing ones (and their manual sums) are kept, so
  it can be run again.
* ``charge_enrollment``: the enrollment, its student, the group (not
  archived), its discount, its charge of the month. The explicit action for
  an enrollment ``charge_month`` skips (a transfer in the month, Q-09).
* ``recalculate_charge``: the enrollment, its student, the group, its
  discount, the charge. By the rule again (the current price, lessons and
  discount; not in an archived group) or to a sum the manager gives (also
  in an archived group); a reason is required.
* ``archive_charge`` / ``restore_charge``: the enrollment, its student, the
  group, the charge.
* ``set_discount`` / ``remove_discount``: the enrollment, its discount.
* ``register_payment``: the student (also archived, ASSUMPTION(Q-14)).
* ``archive_payment`` / ``restore_payment``: the student, the payment.

Archiving a charge or a payment (a mistake; «cancel» on the screens) needs a
reason, kept on the row; archived rows do not count in the balance;
administrators restore them, which clears the reason. A trial lesson is
granted once per student: ``rules.trial_applies`` looks at the student's
other charges, under the student's lock.

The billable lessons are read, not locked, after the group lock: every
writer of their flags (``apps.attendance.services``) holds that lock, so the
set is stable while the charge is computed. The student lock serialises
charges of one student across groups, so the trial lesson is granted once.
The rule itself is ``rules`` (pure but for the trial's history query).

Refusals are ``ValidationError`` keyed by the model field they are about
(``billing_month``, ``group``, ``enrollment``, ``amount``, ``reason``,
``archive_reason``, and ``Discount`` / ``Payment`` fields), or without a key
when they are about the record as a whole (a charge archived meanwhile).
History rows are attributed to ``by``.
"""

from __future__ import annotations

import datetime
from collections.abc import Iterable
from typing import NamedTuple

from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext as _

from apps.attendance.billing import (
    billable_lessons,
    first_billing_month_for,
    first_billing_months,
    has_lessons,
)
from apps.attendance.models import Lesson
from apps.core.months import LAST_MONTH
from apps.core.versions import EditVersion
from apps.groups.models import Enrollment, Group
from apps.students.models import Student

from .models import Charge, Discount, DiscountKind, Payment, PaymentMethod
from .realtime import money_changed
from .rules import fill_charge, has_trial, other_trial_charge, starts_within, studies_in

Actor = AbstractBaseUser | None


class ArchivedCharge(NamedTuple):
    """What ``archive_charge`` did: the cancelled charge, and — when it had the
    trial — the enrollment's first billing month now (which should take the
    trial) and whether that month has a live charge to recalculate, or must
    be charged (S7-OOD-22)."""

    charge: Charge
    trial_month: datetime.date | None = None
    trial_month_charged: bool = False


class ChargeRun(NamedTuple):
    """What ``charge_month`` did: the new charges, how many enrollments were
    charged already, and the enrollments left for the manager (Q-09)."""

    created: list[Charge]
    existing: int
    transfers: list[Enrollment]


# --- charging ---------------------------------------------------------------


def charge_month(group: Group, *, billing_month: datetime.date, by: Actor) -> ChargeRun:
    """Charge every enrollment of ``group`` that studies in ``billing_month``.

    Locks: the group's enrollments, their students, the group, the month's
    discounts and charges (see the module docstring).
    """
    with transaction.atomic():
        pks = list(
            Enrollment.objects.filter(group_id=group.pk).order_by("pk").values_list("pk", flat=True)
        )
        enrollments = list(Enrollment.objects.select_for_update().filter(pk__in=pks).order_by("pk"))
        students = _lock_students({e.student_id for e in enrollments})
        locked_group = _lock_group(group.pk, require_open=True)
        lessons = _month_lessons(locked_group, billing_month)
        charged = [e for e in enrollments if studies_in(e, lessons)]
        starts = first_billing_months(
            locked_group.pk, {e.start_date for e in charged}, up_to=billing_month
        )
        discounts = _lock_discounts(charged)
        existing = {
            charge.enrollment_id
            for charge in Charge.objects.select_for_update()
            .filter(enrollment__in=charged, billing_month=billing_month)
            .order_by("pk")
        }
        created, transfers = [], []
        for enrollment in charged:
            if enrollment.pk in existing:
                continue
            start = starts[enrollment.start_date]
            # ASSUMPTION(Q-09): a transfer is not charged for the month it joins
            # in automatically; the manager charges it explicitly if needed.
            if enrollment.transferred_from_id and starts_within(
                enrollment, billing_month, lessons, start
            ):
                transfers.append(enrollment)
                continue
            enrollment.student = students[enrollment.student_id]
            charge = Charge(enrollment=enrollment, billing_month=billing_month)
            fill_charge(
                charge,
                enrollment=enrollment,
                group=locked_group,
                lessons=lessons,
                discount=discounts.get(enrollment.pk),
                start=start,
            )
            charge.full_clean()
            charge.save_as(by)
            created.append(charge)
        if created:
            money_changed(
                by=by,
                kind="charge",
                group_id=group.pk,
                students=(c.enrollment.student_id for c in created),
            )
    return ChargeRun(created, len(existing), transfers)


def charge_enrollment(enrollment: Enrollment, *, billing_month: datetime.date, by: Actor) -> Charge:
    """Charge one enrollment for ``billing_month`` (also a transfer in its first month).

    Locks: the enrollment, its student, the group, its discount, its charge.
    """
    with transaction.atomic():
        locked = _lock_enrollment(enrollment.pk)
        locked.student = _lock_students({locked.student_id})[locked.student_id]
        group = _lock_group(locked.group_id, require_open=True)
        lessons = _month_lessons(group, billing_month)
        if not studies_in(locked, lessons):
            raise ValidationError(
                {"billing_month": _("The student does not study in the group this month.")}
            )
        discount = _lock_discounts([locked]).get(locked.pk)
        if _lock_charge(locked, billing_month) is not None:
            raise ValidationError(
                {"billing_month": _("This month is already charged for the enrollment.")}
            )
        charge = Charge(enrollment=locked, billing_month=billing_month)
        fill_charge(
            charge,
            enrollment=locked,
            group=group,
            lessons=lessons,
            discount=discount,
            start=first_billing_month_for(group.pk, locked.start_date, up_to=billing_month),
        )
        charge.full_clean()
        charge.save_as(by)
        _charge_changed(locked, by=by)
    return charge


def recalculate_charge(
    charge: Charge,
    *,
    amount: int | None,
    reason: str,
    by: Actor,
    version: EditVersion | None = None,
) -> Charge:
    """Recalculate ``charge``: by the rule again (``amount=None``: the group's
    current price, lessons and discount) or to the given ``amount``.

    The reason is required and kept on the charge; the history shows the
    old and new sums. By the rule needs an open group; a sum by hand is
    possible in an archived group too. Locks: enrollment, student, group,
    discount, charge.
    """
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"reason": _("Say why the charge is recalculated.")})
    if amount is not None and amount < 0:
        raise ValidationError({"amount": _("The sum cannot be negative.")})
    with transaction.atomic():
        enrollment = _lock_owner_of(
            Charge.all_objects, charge.pk, missing=_("The charge is in the archive.")
        )
        group = _lock_group(enrollment.group_id, require_open=amount is None)
        discount = _lock_discounts([enrollment]).get(enrollment.pk)
        locked = _lock_live_charge(charge, version=version)
        if amount is None:
            _recalculate_by_rule(locked, enrollment, group, discount)
        else:
            locked.amount = amount
        locked.reason = reason
        locked.full_clean()
        locked.save_as(by, reason=reason)
        _charge_changed(enrollment, by=by)
    return locked


def archive_charge(
    charge: Charge, *, reason: str, by: Actor, version: EditVersion | None = None
) -> ArchivedCharge:
    """Cancel a charge made by mistake: archive it with ``reason`` (S7-API-01).

    «Cancel» is for a charge that should not exist (a wrong month, a
    duplicate). A month that took place but is forgiven or written off is a
    recalculation with a reason, not a cancellation: the history keeps why.
    The cancelled charge leaves the balance and frees its trial lesson, if
    it had one; the result names the month that should take it now (the
    first billing month by ``first_billing_month_for``). An administrator can
    restore the charge. Locks: enrollment, student, group, the charge.
    """
    reason = _required_archive_reason(reason)
    with transaction.atomic():
        enrollment = _lock_owner_of(
            Charge.all_objects, charge.pk, missing=_("The charge is in the archive.")
        )
        _lock_group(enrollment.group_id, require_open=False)
        locked = _lock_live_charge(charge, version=version)
        locked.archive_reason = reason
        locked.archive(by=by)
        _charge_changed(enrollment, by=by)
        if not locked.trial:
            return ArchivedCharge(locked)
        start = first_billing_month_for(
            enrollment.group_id, enrollment.start_date, up_to=LAST_MONTH
        )
        month = start.billing_month
        charged = (
            month is not None
            and Charge.objects.filter(enrollment=enrollment, billing_month=month).exists()
        )
    return ArchivedCharge(locked, month, charged)


def restore_charge(charge: Charge, *, by: Actor) -> bool:
    """Bring a cancelled charge back (administrators, SPEC §6.1); its
    ``archive_reason`` is cleared. Refused when the month is charged again
    meanwhile, or when the charge has the trial and another live charge of
    the student has it now (S7-OOD-16) — then the way out is to charge the
    month again, which makes a charge without the trial — or when its
    enrollment is in the archive (S7-OOD-23). If the student no longer
    qualifies for the trial, remove it and recalculate an automatic amount.
    Locks: enrollment, student, group, discount, charge."""
    with transaction.atomic():
        enrollment = _lock_owner_of(
            Charge.all_objects, charge.pk, missing=_("The charge no longer exists.")
        )
        if enrollment.is_archived:
            raise ValidationError(_("The enrollment is in the archive: restore it first."))
        group = _lock_group(enrollment.group_id, require_open=False)
        discount = _lock_discounts([enrollment]).get(enrollment.pk)
        locked = Charge.all_objects.select_for_update().get(pk=charge.pk)
        if locked.is_archived and locked.trial:
            if not has_trial(enrollment):
                if locked.amount == locked.calculated_amount:
                    _recalculate_by_rule(locked, enrollment, group, discount)
                else:
                    locked.trial = False
            elif other := other_trial_charge(enrollment.student_id, exclude_pk=locked.pk):
                raise ValidationError(
                    _(
                        "The trial lesson is already in the charge for %(month)s. "
                        "Charge %(this)s again instead of restoring."
                    )
                    % {
                        "month": f"{other.billing_month:%m.%Y}",
                        "this": f"{locked.billing_month:%m.%Y}",
                    }
                )
        restored = _restore_with_reason(locked, by)
        if restored:
            _charge_changed(enrollment, by=by)
        return restored


# --- discounts --------------------------------------------------------------


def set_discount(
    enrollment: Enrollment,
    *,
    kind: DiscountKind,
    percent: int | None = None,
    fixed_price: int | None = None,
    reason: str = "",
    by: Actor,
    version: EditVersion | None = None,
) -> Discount:
    """Give ``enrollment`` this discount, replacing the one it has (one per
    enrollment, SPEC §5.8). A value that does not fit the kind is refused.
    Charges made already keep their sums.

    Locks: the enrollment, its discount.
    """
    with transaction.atomic():
        locked = _lock_enrollment(enrollment.pk)
        discount = _lock_discounts([locked]).get(locked.pk)
        if version is not None:
            previous = (
                Discount.all_objects.archived()
                .filter(enrollment=locked)
                .order_by("-updated_at", "-pk")
                .first()
                if discount is None and version.value not in ("", "new")
                else None
            )
            version.check(discount, previous=previous)
        if discount is None:
            discount = Discount(enrollment=locked)
        discount.kind = kind
        discount.percent = percent
        discount.fixed_price = fixed_price
        discount.reason = reason
        discount.full_clean()
        discount.save_as(by)
        _discount_changed(locked, by=by)
    return discount


def remove_discount(enrollment: Enrollment, *, by: Actor) -> bool:
    """Remove (archive) the discount of ``enrollment``; ``True`` if there was one.

    Locks: the enrollment, its discount.
    """
    with transaction.atomic():
        locked = _lock_enrollment(enrollment.pk)
        discount = _lock_discounts([locked]).get(locked.pk)
        if discount is None:
            return False
        discount.archive(by=by)
        _discount_changed(locked, by=by)
        return True


@transaction.atomic
def restore_discount(discount: Discount, *, by: Actor) -> bool:
    """Restore a discount and notify the affected cards. Locks: enrollment, discount."""
    enrollment = _lock_enrollment(discount.enrollment_id)
    locked = Discount.all_objects.select_for_update().get(pk=discount.pk)
    restored = locked.restore(by=by)
    if restored:
        _discount_changed(enrollment, by=by)
    return restored


# --- payments ---------------------------------------------------------------


def register_payment(
    student: Student,
    *,
    amount: int,
    paid_on: datetime.date,
    method: PaymentMethod,
    comment: str = "",
    by: AbstractBaseUser,
) -> Payment:
    """Record money ``student`` paid, received by ``by``. Locks: the student.

    ASSUMPTION(Q-14): an archived student with a debt can still pay.
    """
    with transaction.atomic():
        locked = _lock_students({student.pk})[student.pk]
        payment = Payment(
            student=locked,
            amount=amount,
            paid_on=paid_on,
            method=method,
            comment=(comment or "").strip(),
            received_by=by,
        )
        payment.full_clean()
        payment.save_as(by)
        _payment_changed(payment, by=by)
    return payment


def archive_payment(
    payment: Payment, *, reason: str, by: Actor, version: EditVersion | None = None
) -> Payment:
    """Cancel a payment entered by mistake: archive it with ``reason`` (S7-API-01).

    It leaves the balance; an administrator can restore it. Locks: the
    student, the payment.
    """
    reason = _required_archive_reason(reason)
    with transaction.atomic():
        stored = Payment.all_objects.filter(pk=payment.pk).values("student_id").first()
        if stored is None:
            raise ValidationError(_("The payment is already cancelled."))
        _lock_students({stored["student_id"]})
        locked = Payment.all_objects.select_for_update().filter(pk=payment.pk).first()
        if locked is not None and version is not None:
            version.check(locked)
        if locked is None or locked.is_archived:
            raise ValidationError(_("The payment is already cancelled."))
        locked.archive_reason = reason
        locked.archive(by=by)
        _payment_changed(locked, by=by)
    return locked


def restore_payment(payment: Payment, *, by: Actor) -> bool:
    """Bring a cancelled payment back (administrators); its ``archive_reason``
    is cleared. Locks: the student, the payment."""
    with transaction.atomic():
        student_ids = Payment.all_objects.filter(pk=payment.pk).values_list("student_id", flat=True)
        _lock_students(list(student_ids))
        locked = Payment.all_objects.select_for_update().get(pk=payment.pk)
        restored = _restore_with_reason(locked, by)
        if restored:
            _payment_changed(locked, by=by)
        return restored


# --- helpers ----------------------------------------------------------------


def _charge_changed(enrollment: Enrollment, *, by: Actor) -> None:
    money_changed(
        by=by,
        kind="charge",
        students=(enrollment.student_id,),
        group_id=enrollment.group_id,
    )


def _discount_changed(enrollment: Enrollment, *, by: Actor) -> None:
    money_changed(
        by=by,
        kind="discount",
        students=(enrollment.student_id,),
        balance=False,
    )


def _payment_changed(payment: Payment, *, by: Actor) -> None:
    money_changed(by=by, kind="payment", students=(payment.student_id,))


def _restore_with_reason(row: Charge | Payment, by: Actor) -> bool:
    """``restore()`` that clears the reason in the same history row; on a
    refusal (a clash) the row stays archived with its reason."""
    if not row.is_archived:
        return False
    reason = row.archive_reason
    row.archive_reason = ""
    try:
        return row.restore(by=by)
    except ValidationError:
        row.archive_reason = reason
        raise


def _month_lessons(group: Group, billing_month: datetime.date) -> list[Lesson]:
    """The billable lessons of the month (``apps.attendance.billing``), or a
    refusal: the month is not open yet, or all its lessons are cancelled."""
    lessons = list(billable_lessons(group.pk, billing_month))
    if lessons:
        return lessons
    month = f"{billing_month:%m.%Y}"
    if has_lessons(group.pk, billing_month):
        message = _("All lessons of %(month)s are cancelled: there is nothing to charge.")
    else:
        message = _(
            "Open %(month)s in the attendance sheet first: the charge is made "
            "from the month's lessons."
        )
    raise ValidationError({"billing_month": message % {"month": month}})


def _recalculate_by_rule(
    charge: Charge, enrollment: Enrollment, group: Group, discount: Discount | None
) -> None:
    fill_charge(
        charge,
        enrollment=enrollment,
        group=group,
        lessons=_month_lessons(group, charge.billing_month),
        discount=discount,
        start=first_billing_month_for(group.pk, enrollment.start_date, up_to=charge.billing_month),
    )


def _required_archive_reason(reason: str) -> str:
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"archive_reason": _("Say why it is cancelled.")})
    return reason


def _lock_enrollment(pk: int) -> Enrollment:
    enrollment = Enrollment.all_objects.select_for_update().get(pk=pk)
    if enrollment.is_archived:
        raise ValidationError({"enrollment": _("The enrollment is in the archive.")})
    return enrollment


def _lock_students(pks: Iterable[int]) -> dict[int, Student]:
    rows = Student.all_objects.select_for_update().filter(pk__in=list(pks)).order_by("pk")
    return {student.pk: student for student in rows}


def _lock_group(pk: int, *, require_open: bool) -> Group:
    group = Group.all_objects.select_for_update().get(pk=pk)
    if require_open and group.is_archived:
        raise ValidationError({"group": _("The group is in the archive.")})
    return group


def _lock_discounts(enrollments: Iterable[Enrollment]) -> dict[int, Discount]:
    rows = Discount.objects.select_for_update().filter(enrollment__in=list(enrollments))
    return {discount.enrollment_id: discount for discount in rows.order_by("pk")}


def _lock_charge(enrollment: Enrollment, billing_month: datetime.date) -> Charge | None:
    return (
        Charge.objects.select_for_update()
        .filter(enrollment=enrollment, billing_month=billing_month)
        .first()
    )


def _lock_owner_of(charges, pk: int, *, missing: str) -> Enrollment:
    """Lock the enrollment of the charge ``pk`` (looked up in ``charges``) and
    its student; ``missing`` is the refusal when there is no such charge (S7-OOD-20)."""
    stored = charges.filter(pk=pk).values("enrollment_id").first()
    if stored is None:
        raise ValidationError(missing)
    enrollment = Enrollment.all_objects.select_for_update().get(pk=stored["enrollment_id"])
    enrollment.student = _lock_students({enrollment.student_id})[enrollment.student_id]
    return enrollment


def _lock_live_charge(charge: Charge, *, version: EditVersion | None) -> Charge:
    """The charge under its lock; a refusal when it was archived meanwhile (S7-API-07)."""
    locked = Charge.all_objects.select_for_update().filter(pk=charge.pk).first()
    if locked is not None and version is not None:
        version.check(locked)
    if locked is None or locked.is_archived:
        raise ValidationError(_("The charge is in the archive."))
    return locked
