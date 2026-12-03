from django.urls import reverse

from apps.realtime.topics import record_access, register_topic_access, topic_for
from apps.students.models import Student
from apps.ui.card_regions import CardRegion, RegionContent, register_card_region
from apps.waitlist.models import Application

from .interaction_forms import InteractionForm
from .models import Interaction
from .policy import can_archive_interaction, can_log_interaction

FEED_ID = "interaction-feed"
REGION_TEMPLATE = "tasks/interaction_region.html"
FEED_TEMPLATE = "tasks/interaction_feed.html"
HOSTS = {"student": Student, "application": Application}


def _scope(records, user):
    return records if can_log_interaction(user) else records.none()


def feed_context(record, user, form=None):
    host = record._meta.model_name
    in_student_feed = host == "student"
    rows = (
        ()
        if in_student_feed
        else (
            Interaction.objects.filter(**{host: record})
            .select_related("author")
            .order_by("-at", "-pk")[:20]
        )
    )
    return {
        "topic": topic_for(record, namespace=f"interactions.{host}"),
        "in_student_feed": in_student_feed,
        "form": form if form is not None else InteractionForm(),
        "add_url": reverse("tasks:interaction_add", args=[host, record.pk]),
        "can_add": not record.is_archived
        and not (isinstance(record, Application) and record.student.is_archived),
        "items": [
            {
                "entry": row,
                "archive_url": (
                    reverse("tasks:interaction_archive", args=[host, record.pk, row.pk])
                    if can_archive_interaction(user, row)
                    else None
                ),
            }
            for row in rows
        ],
    }


def interaction_region(record, user):
    if not can_log_interaction(user):
        return None
    return RegionContent(
        context=feed_context(record, user),
        history_records=Interaction.all_objects.filter(**{record._meta.model_name: record}).only(
            "pk"
        ),
    )


def register():
    for host, model in HOSTS.items():
        register_card_region(
            CardRegion(
                model=model,
                key="interactions",
                template_name=REGION_TEMPLATE,
                fragment_id=FEED_ID,
                build=interaction_region,
                order=41 if host == "student" else 40,
            )
        )
        register_topic_access(f"interactions.{host}", record_access(model, _scope))
