"""Operations on reference data that other apps call."""

from __future__ import annotations

from collections.abc import Iterable

from django.contrib.auth.base_user import AbstractBaseUser
from django.db import transaction

from .models import Branch


@transaction.atomic
def set_staff_branches(user: AbstractBaseUser, branches: Iterable[Branch]) -> None:
    """Make ``user`` work at exactly ``branches``.

    Writes go through ``Branch.staff`` (the forward side) so each affected
    branch gets a history row. Writing through ``user.branches`` is refused,
    see ``apps.catalog.signals``.
    """
    wanted = {branch.pk: branch for branch in branches}
    current = {branch.pk: branch for branch in Branch.all_objects.filter(staff=user)}
    for pk in current.keys() - wanted.keys():
        current[pk].staff.remove(user)
    for pk in wanted.keys() - current.keys():
        wanted[pk].staff.add(user)
