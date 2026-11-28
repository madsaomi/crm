"""Rules for changing staff accounts, shared by the staff views and forms."""

from __future__ import annotations

from apps.accounts.models import User


def can_change_access(actor: User, target: User) -> bool:
    """May ``actor`` change ``target``'s role or deactivate them?

    Nobody changes their own access: an administrator could otherwise lock
    themselves (and possibly everyone) out by demoting or deactivating
    their own account.
    """
    return actor.pk != target.pk
