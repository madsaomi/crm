"""Who sees and handles contracts (SPEC §4, §5.10).

Contracts — numbers, statuses and scans — are for administrators and managers
only (``accounts.roles.CONTRACT_ROLES``, the one definition these helpers
ask): a teacher or a supporter gets no contracts region, no contract screen,
no contract changes in any history and no scan. Restoring an archived
contract is for administrators (SPEC §6.1).
"""

from __future__ import annotations

from django.contrib.auth.base_user import AbstractBaseUser
from django.db.models import Model

from apps.accounts.roles import (
    CONTRACT_ROLES as CONTRACT_ROLES,  # the one definition
)
from apps.accounts.roles import Role, can_act_as, can_handle_contracts

from .models import Contract

RESTORE_ROLES = (Role.ADMIN,)
CONTRACT_MODELS: tuple[type[Model], ...] = (Contract,)


def _all_fields(model: type[Model]) -> frozenset[str]:
    """Every stored field of ``model``: a whole contract row is private."""
    return frozenset(field.name for field in model._meta.concrete_fields)


def can_see_contracts(user: AbstractBaseUser) -> bool:
    """Numbers, statuses and scans: administrators and managers (SPEC §4)."""
    return can_handle_contracts(user)


def can_change_contracts(user: AbstractBaseUser) -> bool:
    """Creating, editing, cancelling: the same roles."""
    return can_handle_contracts(user)


def can_restore_contracts(user: AbstractBaseUser) -> bool:
    return can_act_as(user, *RESTORE_ROLES)


def history_withheld_fields(user: AbstractBaseUser) -> dict[type[Model], frozenset[str]]:
    """Contract fields whose changes ``user`` may not see in a card's history.

    The contracts region is not built for such a user at all, so its rows
    never reach a history; this is the second line, for any card that would.
    """
    if can_see_contracts(user):
        return {}
    return {model: _all_fields(model) for model in CONTRACT_MODELS}
