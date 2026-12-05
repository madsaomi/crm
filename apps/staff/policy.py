"""Rules for changing staff accounts, shared by the staff views and forms."""

from __future__ import annotations

from apps.accounts.models import User
from apps.accounts.roles import Role

# Who may open the staff list (names, roles, phones): everyone but teachers.
# Teachers see no phones anywhere (user's decision, 2026-12-01).
STAFF_READ_ROLES: tuple[Role, ...] = (Role.ADMIN, Role.MANAGER, Role.SUPPORTER)


def can_manage_account(actor: User, target: User) -> bool:
    """May ``actor`` act on ``target``'s account at all (edit, password, activity)?

    A Django superuser's account is managed only by a superuser: the CRM role
    «Administrator» deliberately does not open ``/admin/``, and changing a
    superuser's password (or deactivating them) would hand it over anyway.
    """
    return actor.is_superuser or not target.is_superuser


def manageable_staff(actor: User):
    """The staff rows ``actor`` may act on: a superuser's account only for a superuser."""
    rows = User.objects.all()
    return rows if actor.is_superuser else rows.exclude(is_superuser=True)


def can_change_access(actor: User, target: User) -> bool:
    """May ``actor`` change ``target``'s role or deactivate them?

    Nobody changes their own access: an administrator could otherwise lock
    themselves (and possibly everyone) out by demoting or deactivating
    their own account.
    """
    return can_manage_account(actor, target) and actor.pk != target.pk
