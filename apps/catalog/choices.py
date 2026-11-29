"""Option lists for filters that point at reference data (used by other apps too)."""

from __future__ import annotations

from collections.abc import Iterable

from .models import Branch, Direction


def branch_choices(user=None) -> Iterable[tuple[int, str]]:
    return Branch.objects.values_list("pk", "name")


def direction_choices(user=None) -> Iterable[tuple[int, str]]:
    return Direction.objects.values_list("pk", "name")
