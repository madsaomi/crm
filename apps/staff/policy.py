"""Rules for changing staff accounts, shared by the staff views and forms."""

from __future__ import annotations

from apps.accounts.models import User
from apps.accounts.roles import Role, can_act_as

# Who may open the staff list (names, roles, phones): everyone but teachers.
# Teachers see no phones anywhere (user's decision, 2026-12-01).
STAFF_READ_ROLES: tuple[Role, ...] = (Role.ADMIN, Role.MANAGER, Role.SUPPORTER)


def can_see_staff(user) -> bool:
    """Whether ``user`` may open the staff screens (not teachers)."""
    return can_act_as(user, *STAFF_READ_ROLES)


def can_change_access(actor: User, target: User) -> bool:
    """May ``actor`` change ``target``'s role or deactivate them?

    Nobody changes their own access: an administrator could otherwise lock
    themselves (and possibly everyone) out by demoting or deactivating
    their own account.
    """
    return actor.pk != target.pk
