"""Tasks and communication log timeline sources."""

from __future__ import annotations

import datetime

from django.db.models import Q
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy

from apps.students.timeline import (
    KIND_COMMUNICATION,
    TimelineEvent,
    TimelineSource,
    actor_name,
    register_timeline_source,
)

from .models import Interaction, Task, TaskStatus
from .policy import INTERACTION_ROLES, TASK_ROLES, can_archive_interaction, visible_tasks


def interaction_events(
    student, user, before: datetime.datetime | None, limit: int
) -> list[TimelineEvent]:
    qs = Interaction.objects.filter(student=student).select_related("author")
    if before is not None:
        qs = qs.filter(at__lt=before)
    qs = qs.order_by("-at", "-pk")[:limit]

    events: list[TimelineEvent] = []
    for item in qs:
        details = item.summary
        if item.next_step:
            details = f"{details} · {item.next_step}"
        events.append(
            TimelineEvent(
                at=item.at,
                kind=KIND_COMMUNICATION,
                icon="list-check",
                title=f"{item.get_kind_display()} ({item.get_direction_display()})",
                details=details,
                actor=actor_name(item.author),
                archive_url=(
                    reverse("tasks:interaction_archive", args=["student", student.pk, item.pk])
                    if can_archive_interaction(user, item)
                    else ""
                ),
                archive_target="interaction-feed",
            )
        )
    return events


def task_events(student, user, before: datetime.datetime | None, limit: int) -> list[TimelineEvent]:
    qs = visible_tasks(Task.objects.filter(student=student), user).select_related(
        "assignee", "done_by"
    )
    if before is not None:
        qs = qs.filter(Q(done_at__lt=before) | Q(done_at__isnull=True, created_at__lt=before))
    qs = qs.order_by("-created_at", "-pk")[:limit]

    events: list[TimelineEvent] = []
    for task in qs:
        at = task.done_at or task.created_at
        if before is not None and at >= before:
            continue
        details = task.result if task.status == TaskStatus.DONE else f"{task.due_date:%d.%m.%Y}"
        events.append(
            TimelineEvent(
                at=at,
                kind=KIND_COMMUNICATION,
                icon="list-check",
                title=_("Task: %(title)s (%(status)s)")
                % {"title": task.title, "status": task.get_status_display()},
                details=details,
                url=task.get_absolute_url(),
                actor=actor_name(task.done_by or task.assignee),
            )
        )
    return events


def register_tasks_timeline() -> None:
    register_timeline_source(
        TimelineSource(
            key="tasks_interactions",
            label=_lazy("Communication"),
            roles=INTERACTION_ROLES,
            events=interaction_events,
            kind=KIND_COMMUNICATION,
            order=15,
        )
    )
    register_timeline_source(
        TimelineSource(
            key="tasks_tasks",
            label=_lazy("Tasks"),
            roles=TASK_ROLES,
            events=task_events,
            kind=KIND_COMMUNICATION,
            order=35,
        )
    )
