"""Contracts timeline source (administrators and managers only)."""

from __future__ import annotations

import datetime

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy

from apps.students.timeline import (
    KIND_CHANGES,
    TimelineEvent,
    TimelineSource,
    register_timeline_source,
)

from .models import Contract
from .policy import CONTRACT_ROLES


def contract_events(
    student, user, before: datetime.datetime | None, limit: int
) -> list[TimelineEvent]:
    qs = Contract.objects.filter(student=student)
    if before is not None:
        qs = qs.filter(created_at__lt=before)
    qs = qs.order_by("-created_at", "-pk")[:limit]

    events: list[TimelineEvent] = []
    for contract in qs:
        events.append(
            TimelineEvent(
                at=contract.created_at,
                kind=KIND_CHANGES,
                icon="receipt-2",
                title=_("Contract %(number)s (%(status)s)")
                % {"number": contract.number, "status": contract.get_status_display()},
                details=contract.comment,
                url=contract.get_absolute_url(),
            )
        )
    return events


def register_contracts_timeline() -> None:
    register_timeline_source(
        TimelineSource(
            key="contracts",
            label=_lazy("Contracts"),
            roles=CONTRACT_ROLES,
            events=contract_events,
            kind=KIND_CHANGES,
            order=70,
        )
    )
