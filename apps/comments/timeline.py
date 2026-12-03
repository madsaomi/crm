"""Comments timeline source."""

from __future__ import annotations

import datetime

from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy

from apps.accounts.roles import Role
from apps.students.timeline import (
    KIND_COMMUNICATION,
    TimelineEvent,
    TimelineSource,
    actor_name,
    register_timeline_source,
)

from .feed import ARCHIVE, comment_url_name
from .models import comments_for
from .policy import can_archive_comment


def comment_events(
    student, user, before: datetime.datetime | None, limit: int
) -> list[TimelineEvent]:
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


def register_comments_timeline() -> None:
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
