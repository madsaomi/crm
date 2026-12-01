"""Staff roles and the single place where role decisions are made.

Access model:

* Every CRM screen is guarded by the predicates in this module —
  ``can_act_as(user, Role.MANAGER)`` — usually through the view guards in
  ``apps.accounts.access`` (``@role_required``, ``RoleRequiredMixin``).
  Nothing else compares role strings.
* Administrators (``Role.ADMIN``) and Django superusers pass every role gate.
* The Django admin (``/admin/``) is a separate maintenance tool open to
  superusers only (``apps.core.admin_site``); CRM roles do not grant it.

Use ``can_act_as`` to decide *whether* a user may do something, and
``user_role`` / ``is_admin`` when you need the exact role (e.g. to scope a
teacher to their own groups).

This module must stay import-light: ``accounts.models`` imports it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.db import models
from django.utils.translation import gettext_lazy as _

if TYPE_CHECKING:
    from django.contrib.auth.models import AnonymousUser

    from .models import User

    AnyUser = User | AnonymousUser


class Role(models.TextChoices):
    ADMIN = "admin", _("Administrator")
    MANAGER = "manager", _("Manager")
    TEACHER = "teacher", _("Teacher")
    SUPPORTER = "supporter", _("Supporter")


def user_role(user: AnyUser) -> Role | None:
    """The user's exact role, or ``None`` for anonymous users."""
    if not user.is_authenticated:
        return None
    return Role(user.role)


def is_admin(user: AnyUser) -> bool:
    """True for CRM administrators and Django superusers."""
    return user.is_authenticated and (user.is_superuser or user.role == Role.ADMIN)


def can_act_as(user: AnyUser, role: Role, *more_roles: Role) -> bool:
    """Access gate: may ``user`` act in any of the given roles?

    Administrators pass every gate.
    """
    if not user.is_authenticated:
        return False
    return is_admin(user) or user.role in (role, *more_roles)


# Who handles money — prices, charges, discounts, payments, debts (SPEC §4):
# administrators and managers. ``groups.policy.can_see_price`` and
# ``billing.policy`` both ask this, so the rule is written once.
MONEY_ROLES: tuple[Role, ...] = (Role.ADMIN, Role.MANAGER)


def can_handle_money(user: AnyUser) -> bool:
    """Whether ``user`` sees and handles money (administrators and managers)."""
    return can_act_as(user, *MONEY_ROLES)


# Who handles contracts — their numbers, statuses and scans (SPEC §4, §5.10):
# administrators and managers, the same roles as money, but named apart so the
# contract rule can change without changing who sees money.
# The «Contracts» section (status, scan, history) is for these roles only. The
# contract *number* on an enrollment is a different thing: administrators,
# managers and supporters see it, only a teacher does not (user's decision,
# review 08-1 S8-04), so a supporter sees the number but no contract.
CONTRACT_ROLES: tuple[Role, ...] = (Role.ADMIN, Role.MANAGER)


def can_handle_contracts(user: AnyUser) -> bool:
    """Whether ``user`` sees and handles contracts (administrators and managers)."""
    return can_act_as(user, *CONTRACT_ROLES)
