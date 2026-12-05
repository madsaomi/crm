"""Student card timeline registry: a single chronological feed across apps.

Lower apps (``students``) define the registry and ``TimelineEvent``; upper
apps (``billing``, ``attendance``, ``catchups``, ``groups``, ``waitlist``,
``contracts``, ``tasks``) register their own ``TimelineSource`` from
``AppConfig.ready()``. A lower app's events (comments) are wired in by
``students`` itself, which may import it.

Each source enforces its own role permissions and queries at most 1-2 times
with ``select_related``, filtering by ``before`` and ``limit`` in the database.
"""

from __future__ import annotations

import datetime
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from django.utils import formats, timezone
from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _

from apps.accounts.roles import Role, can_act_as

from .policy import visible_students

if TYPE_CHECKING:
    from .models import Student

DEFAULT_LIMIT = 30

KIND_BILLING = "billing"
KIND_ATTENDANCE = "attendance"
KIND_CATCHUPS = "catchups"
KIND_COMMUNICATION = "communication"
KIND_CHANGES = "changes"

TIMELINE_KINDS: tuple[tuple[str, str | Promise], ...] = (
    (KIND_BILLING, _("Payments")),
    (KIND_ATTENDANCE, _("Attendance")),
    (KIND_CATCHUPS, _("Catch-ups")),
    (KIND_COMMUNICATION, _("Communication")),
    (KIND_CHANGES, _("Changes")),
)


@dataclass(frozen=True)
class TimelineEvent:
    at: datetime.datetime
    kind: str
    icon: str
    title: str
    details: str = ""
    url: str = ""
    actor: str = ""
    archive_url: str = ""
    archive_target: str = ""
    is_comment: bool = False


@dataclass(frozen=True, kw_only=True)
class TimelineSource:
    key: str
    label: str | Promise
    roles: tuple[Role, ...]
    events: Callable[[Student, Any, datetime.datetime | None, int], list[TimelineEvent]]
    kind: str = KIND_CHANGES
    order: int = 100


@dataclass(frozen=True)
class TimelinePage:
    events: tuple[TimelineEvent, ...]
    has_more: bool
    next_before: str


@dataclass(frozen=True)
class TimelineDay:
    date: datetime.date
    label: str
    events: tuple[TimelineEvent, ...]


_sources: dict[str, TimelineSource] = {}


def register_timeline_source(source: TimelineSource) -> None:
    """Add or replace (by ``key``) a timeline source; safe to call more than once."""
    _sources[source.key] = source


def unregister_timeline_source(key: str) -> TimelineSource | None:
    """Remove a timeline source by ``key`` (for tests)."""
    return _sources.pop(key, None)


def event_datetime(
    day: datetime.date,
    created_at: datetime.datetime | None = None,
) -> datetime.datetime:
    """Turn a date into an aware datetime in the active timezone.

    Uses ``created_at``'s local time when it falls on ``day`` so same-day
    events keep their real chronological order; otherwise noon on ``day``.
    """
    tz = timezone.get_current_timezone()
    if created_at is not None:
        local_created = timezone.localtime(created_at, tz)
        if local_created.date() == day:
            return local_created
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time(12, 0)), tz)


def actor_name(user) -> str:
    """Readable display name for an actor user, or empty string."""
    if user is None:
        return ""
    return user.get_full_name() or user.get_username()


def timeline_kinds_for(user) -> list[tuple[str, str | Promise]]:
    """Filter chip ``(kind, label)`` pairs available to ``user``."""
    allowed_kinds = {source.kind for source in _sources.values() if can_act_as(user, *source.roles)}
    return [(kind, label) for kind, label in TIMELINE_KINDS if kind in allowed_kinds]


def timeline_for(
    student: Student,
    user,
    *,
    before: datetime.datetime | None = None,
    limit: int = DEFAULT_LIMIT,
    kind: str | None = None,
) -> list[TimelineEvent]:
    """Merge registered sources for ``student`` visible to ``user``, newest first."""
    from .models import Student as StudentModel

    if limit <= 0:
        return []
    if not visible_students(StudentModel.all_objects.filter(pk=student.pk), user).exists():
        return []

    selected_kind = (kind or "").strip()
    merged: list[TimelineEvent] = []
    for source in sorted(_sources.values(), key=lambda s: (s.order, s.key)):
        if selected_kind and source.kind != selected_kind:
            continue
        if not can_act_as(user, *source.roles):
            continue
        merged.extend(source.events(student, user, before, limit))

    merged.sort(key=lambda event: event.at, reverse=True)
    return merged[:limit]


def timeline_page(
    student: Student,
    user,
    *,
    before: datetime.datetime | None = None,
    limit: int = DEFAULT_LIMIT,
    kind: str | None = None,
) -> TimelinePage:
    """One page of timeline events with cursor pagination metadata."""
    events = timeline_for(student, user, before=before, limit=limit + 1, kind=kind)
    has_more = len(events) > limit
    page_events = tuple(events[:limit])
    next_before = page_events[-1].at.isoformat() if has_more and page_events else ""
    return TimelinePage(events=page_events, has_more=has_more, next_before=next_before)


def day_label(day: datetime.date, today: datetime.date) -> str:
    """Human-friendly day heading: Today, Yesterday, or «2 December»."""
    if day == today:
        return str(_("Today"))
    if day == today - datetime.timedelta(days=1):
        return str(_("Yesterday"))
    fmt = "j E" if day.year == today.year else "j E Y"
    return formats.date_format(day, fmt)


def group_events_by_day(
    events: Sequence[TimelineEvent],
    *,
    today: datetime.date | None = None,
) -> list[TimelineDay]:
    """Group pre-sorted events by local calendar date."""
    if not events:
        return []
    ref_today = today or timezone.localdate()
    tz = timezone.get_current_timezone()
    groups: list[TimelineDay] = []
    current_date: datetime.date | None = None
    bucket: list[TimelineEvent] = []

    for event in events:
        local_date = timezone.localtime(event.at, tz).date()
        if current_date is None or local_date != current_date:
            if bucket and current_date is not None:
                groups.append(
                    TimelineDay(
                        date=current_date,
                        label=day_label(current_date, ref_today),
                        events=tuple(bucket),
                    )
                )
            current_date = local_date
            bucket = [event]
        else:
            bucket.append(event)

    if bucket and current_date is not None:
        groups.append(
            TimelineDay(
                date=current_date,
                label=day_label(current_date, ref_today),
                events=tuple(bucket),
            )
        )
    return groups
