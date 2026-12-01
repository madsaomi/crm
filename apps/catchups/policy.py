"""Who sees and handles catch-ups (SPEC §4, §5.7).

Admins, managers and supporters read catch-ups; administrators and supporters
schedule, mark and cancel them; a manager only reads — they watch absences
and hand them to supporters (ASSUMPTION(Q-20)). Teachers get no catch-up
screen at all. Restoring an archived catch-up is for administrators (SPEC
§6.1). Phone numbers are governed by ``students.policy.can_see_contacts``
(the student search of the form), not re-decided here.
"""

from __future__ import annotations

from django.contrib.auth.base_user import AbstractBaseUser
from django.db.models import Model

from apps.accounts.roles import Role, can_act_as

from .models import CatchUp

READ_ROLES = (Role.ADMIN, Role.MANAGER, Role.SUPPORTER)
# ASSUMPTION(Q-20): a manager only reads; creating and marking is for
# administrators and supporters.
WRITE_ROLES = (Role.ADMIN, Role.SUPPORTER)
RESTORE_ROLES = (Role.ADMIN,)

CATCHUP_MODELS: tuple[type[Model], ...] = (CatchUp,)


def _all_fields(model: type[Model]) -> frozenset[str]:
    """Every stored field of ``model``: a whole catch-up row is private to its roles."""
    return frozenset(field.name for field in model._meta.concrete_fields)


def can_see_catchups(user: AbstractBaseUser) -> bool:
    """Admins, managers and supporters see the queue and catch-ups (SPEC §4)."""
    return can_act_as(user, *READ_ROLES)


def can_change_catchups(user: AbstractBaseUser) -> bool:
    """Scheduling, marking and cancelling: admins and supporters (ASSUMPTION(Q-20))."""
    return can_act_as(user, *WRITE_ROLES)


def can_restore_catchups(user: AbstractBaseUser) -> bool:
    return can_act_as(user, *RESTORE_ROLES)


def history_withheld_fields(user: AbstractBaseUser) -> dict[type[Model], frozenset[str]]:
    """Catch-up fields whose changes ``user`` may not see in a card's history.

    The catch-ups region is not built for a teacher at all, so its rows never
    reach a history; this is the second line, for any card that would.
    """
    if can_see_catchups(user):
        return {}
    return {model: _all_fields(model) for model in CATCHUP_MODELS}
