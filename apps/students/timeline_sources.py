"""Student card changes timeline source (student and, if allowed, contacts)."""

from __future__ import annotations

import datetime
from urllib.parse import quote

from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy

from apps.accounts.roles import Role
from apps.comments.feed import ARCHIVE, comment_url_name
from apps.comments.models import comments_for
from apps.comments.policy import can_archive_comment
from apps.ui.card_regions import RegionContent
from apps.ui.history import history_entries

from .models import Contact
from .policy import can_see_contacts
from .timeline import (
    DEFAULT_LIMIT,
    KIND_CHANGES,
    KIND_COMMUNICATION,
    TimelineEvent,
    TimelineSource,
    actor_name,
    group_events_by_day,
    register_timeline_source,
    timeline_kinds_for,
    timeline_page,
)


def student_change_events(
    student, user, before: datetime.datetime | None, limit: int
) -> list[TimelineEvent]:
    records = [student]
    if can_see_contacts(user):
        records.extend(Contact.all_objects.filter(student=student))

    entries = history_entries(*records)
    events: list[TimelineEvent] = []
    for entry in entries:
        if before is not None and entry.at >= before:
            continue
        change_parts = [
            f"{c.label}: {c.new}" if entry.is_creation else f"{c.label}: {c.old} → {c.new}"
            for c in entry.changes
        ]
        events.append(
            TimelineEvent(
                at=entry.at,
                kind=KIND_CHANGES,
                icon="history",
                title=f"{entry.action_label} · {entry.subject}",
                details="; ".join(change_parts),
                actor=actor_name(entry.actor),
            )
        )
        if len(events) >= limit:
            break
    return events


def comment_events(
    student, user, before: datetime.datetime | None, limit: int
) -> list[TimelineEvent]:
    """The student's comments. Registered here, not in ``comments``: the
    comment app is a lower layer and must not import the student card."""
    qs = comments_for(student).select_related("author")
    if before is not None:
        qs = qs.filter(created_at__lt=before)
    qs = qs.order_by("-created_at", "-pk")[:limit]

    return [
        TimelineEvent(
            at=comment.created_at,
            kind=KIND_COMMUNICATION,
            icon="list-check",
            title=_("Comment"),
            details=comment.text,
            actor=actor_name(comment.author),
            archive_url=(
                reverse(
                    comment_url_name("students:student", ARCHIVE), args=[student.pk, comment.pk]
                )
                if can_archive_comment(user, comment)
                else ""
            ),
            archive_target="comments",
            is_comment=True,
        )
        for comment in qs
    ]


def register_student_timeline() -> None:
    register_timeline_source(
        TimelineSource(
            key="comments",
            label=_lazy("Comments"),
            roles=tuple(Role),
            events=comment_events,
            kind=KIND_COMMUNICATION,
            order=25,
        )
    )
    register_timeline_source(
        TimelineSource(
            key="student_changes",
            label=_lazy("Card changes"),
            roles=(Role.ADMIN, Role.MANAGER, Role.SUPPORTER, Role.TEACHER),
            events=student_change_events,
            kind=KIND_CHANGES,
            order=90,
        )
    )


def timeline_context(
    student,
    user,
    *,
    kind: str = "",
    before: datetime.datetime | None = None,
    limit: int = DEFAULT_LIMIT,
) -> dict:
    """Build template context for the student timeline region and HTMX fragments."""
    page = timeline_page(student, user, before=before, limit=limit, kind=kind)
    timeline_url = reverse("students:student_timeline", args=[student.pk])
    more_params = []
    if kind:
        more_params.append(f"kind={kind}")
    if page.next_before:
        more_params.append(f"before={quote(page.next_before)}")
    more_url = f"{timeline_url}?{'&'.join(more_params)}" if more_params else timeline_url
    return {
        "days": group_events_by_day(page.events),
        "has_more": page.has_more,
        "next_before": page.next_before,
        "more_url": more_url,
        "timeline_url": timeline_url,
        "selected_kind": kind,
        "kinds": timeline_kinds_for(user),
        "empty_text": _("No events yet."),
    }


def student_timeline_region(student, user) -> RegionContent | None:
    """The lazy timeline in the student card's feed."""
    return RegionContent(
        context={"timeline_url": reverse("students:student_timeline", args=[student.pk])}
    )
