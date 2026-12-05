"""Attach the task screens to the navigation, home and host record cards."""

from dataclasses import dataclass

from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from apps.accounts.roles import Role
from apps.groups.models import Group
from apps.students.models import Student
from apps.ui.card_regions import CardRegion, RegionContent, register_card_region
from apps.ui.home import HomePanel, HomeStat, StatValue, register_home_panel, register_home_stat
from apps.ui.navigation import HOME, HeaderLink, register_header_link
from apps.waitlist.models import Application

from . import realtime
from .models import Task, TaskStatus
from .policy import visible_tasks
from .presentation import history_withheld


@dataclass(frozen=True)
class LiveTaskStat(StatValue):
    fragment_id: str = "overdue-tasks"
    topic: str = ""
    fragment_url: str = ""


def overdue_stat(user, today):
    count = Task.objects.filter(assignee=user, due_date__lt=today, status=TaskStatus.OPEN).count()
    return LiveTaskStat(
        value=str(count),
        url=reverse("tasks:task_list", query={"tab": "overdue"}),
        alert=count > 0,
        topic=realtime.personal_topic(user.pk),
        fragment_url=reverse("tasks:home_fragment", args=["overdue-tasks"]),
    )


def home_tasks(user, today, request=None):
    tasks = Task.objects.filter(
        assignee=user, due_date__lte=today, status=TaskStatus.OPEN
    ).order_by("due_date", "due_time", "pk")
    return {
        "tasks": tasks,
        "today": today,
        "topic": realtime.personal_topic(user.pk),
        "fragment_url": reverse("tasks:home_fragment", args=["my-tasks"]),
    }


def task_region(record, user):
    field = record._meta.model_name
    tasks = visible_tasks(Task.all_objects.filter(**{field: record}), user)
    return RegionContent(
        context={
            "tasks": tasks.filter(status=TaskStatus.OPEN, archived_at__isnull=True)
            .select_related("assignee")
            .order_by("due_date", "due_time", "pk"),
            "topic": realtime.list_topic(user),
            "create_url": None
            if record.is_archived
            else reverse(
                "tasks:task_create", query={field: record.pk, "next": record.get_absolute_url()}
            ),
        },
        history_records=tasks,
        withheld_fields=history_withheld(user),
    )


def register():
    roles = tuple(Role)
    register_header_link(
        HeaderLink(
            key="tasks",
            label=_("Tasks"),
            url_name="tasks:task_list",
            roles=roles,
            group=HOME,
            order=110,
            icon="list-check",
        )
    )
    register_home_stat(
        HomeStat(
            key="overdue-tasks",
            label=_("Overdue tasks"),
            roles=roles,
            value=overdue_stat,
            order=5,
        )
    )
    register_home_panel(
        HomePanel(
            key="my-tasks",
            roles=roles,
            template_name="tasks/home_panel.html",
            build=home_tasks,
            order=5,
        )
    )
    for model in (Student, Group, Application):
        register_card_region(
            CardRegion(
                key="tasks",
                model=model,
                template_name="tasks/card_region.html",
                fragment_id="record-tasks",
                build=task_region,
                order=40,
            )
        )
    realtime.register()
