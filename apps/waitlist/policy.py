"""Who sees and handles applications (SPEC §4, §5.3).

Reading the waiting list — the list, the cards and the «Applications» region
of the student card — is for administrators, managers and supporters.
Creating, changing, commenting on and enrolling from an application is for
administrators and managers. Restoring an archived application is for
administrators (SPEC §6.1). A teacher has no access to applications at all.

Phone numbers of the student and their parents are shown only to who sees
contacts (``students.policy.can_see_contacts``); the rule is asked, not
copied. With today's roles everyone who reads applications also sees
contacts, so the «phones hidden» branch of the card is not reachable yet
(S9-09); it stays so that narrowing either rule later cannot leak phones.
"""

from __future__ import annotations

from django.contrib.auth.base_user import AbstractBaseUser

from apps.accounts.roles import Role, can_act_as
from apps.students.policy import can_see_contacts

WAITLIST_ROLES: tuple[Role, ...] = (Role.ADMIN, Role.MANAGER, Role.SUPPORTER)
WAITLIST_WRITE_ROLES: tuple[Role, ...] = (Role.ADMIN, Role.MANAGER)
RESTORE_ROLES: tuple[Role, ...] = (Role.ADMIN,)


def can_see_waitlist(user: AbstractBaseUser) -> bool:
    """The list and the cards: administrators, managers and supporters."""
    return can_act_as(user, *WAITLIST_ROLES)


def can_change_waitlist(user: AbstractBaseUser) -> bool:
    """Creating, changing, commenting and enrolling: administrators and managers."""
    return can_act_as(user, *WAITLIST_WRITE_ROLES)


def can_restore_waitlist(user: AbstractBaseUser) -> bool:
    return can_act_as(user, *RESTORE_ROLES)


def can_see_phones(user: AbstractBaseUser) -> bool:
    """Phone numbers of the student and their parents (the students rule)."""
    return can_see_contacts(user)
