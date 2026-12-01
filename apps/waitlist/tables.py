"""What the application card shows for the matching groups, built outside the
template so it stays testable and the URLs come from ``links``."""

from __future__ import annotations

from dataclasses import dataclass

from django.utils.functional import Promise

from apps.groups.models import Group
from apps.groups.seats import seats_label

from . import links, matching
from .models import Application


@dataclass(frozen=True)
class MatchingRow:
    match: matching.GroupMatch
    seats: str
    enroll_url: str | None

    @property
    def group(self) -> Group:
        return self.match.group

    @property
    def notes(self) -> tuple[str | Promise, ...]:
        return self.match.notes


def matching_rows(application: Application, *, can_change: bool) -> list[MatchingRow]:
    """Candidate groups, best first; «Enroll» only for who may enroll."""
    return [
        MatchingRow(
            match=match,
            seats=seats_label(match.group),
            enroll_url=(links.enroll_url(application, match.group.pk) if can_change else None),
        )
        for match in matching.matching_groups(application)
    ]
