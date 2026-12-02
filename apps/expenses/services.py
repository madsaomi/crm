"""Expense writes lock only their own row, after tasks in the global lock order."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils.translation import gettext as _

from apps.accounts.roles import can_handle_money, is_admin
from apps.core.versions import EditVersion

from .models import Expense


@transaction.atomic
def save_expense(expense: Expense, *, by, version: EditVersion | None = None) -> Expense:
    if not can_handle_money(by):
        raise PermissionDenied
    if expense.pk is None:
        expense.paid_by = by
    else:
        locked = (version or EditVersion("")).lock_and_check(expense)
        if locked.is_archived:
            raise ValidationError(_("Restore this expense before editing it."))
        expense.paid_by_id = locked.paid_by_id
        expense.archived_at = locked.archived_at
        expense.archived_by_id = locked.archived_by_id
    expense.full_clean()
    expense.save_as(by)
    return expense


@transaction.atomic
def archive_expense(expense: Expense, *, by) -> bool:
    if not can_handle_money(by):
        raise PermissionDenied
    return Expense.all_objects.select_for_update().get(pk=expense.pk).archive(by=by)


@transaction.atomic
def restore_expense(expense: Expense, *, by) -> bool:
    if not is_admin(by):
        raise PermissionDenied
    return Expense.all_objects.select_for_update().get(pk=expense.pk).restore(by=by)
