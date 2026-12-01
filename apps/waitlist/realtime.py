from apps.groups.events import enrollment_topics
from apps.realtime.publish import notify_changes
from apps.realtime.topics import record_access, register_topic_access, topic_for

from .models import Application
from .policy import can_see_waitlist

LIST_TOPIC = "waitlist.list"
MATCHING_TOPIC = "waitlist.matching"


def _read_access(user, key):
    return can_see_waitlist(user)


def _visible_applications(queryset, user):
    return queryset if can_see_waitlist(user) else queryset.none()


def _matching_topic(sender, **kwargs):
    return MATCHING_TOPIC


def register() -> None:
    register_topic_access(LIST_TOPIC, _read_access)
    register_topic_access(MATCHING_TOPIC, _read_access)
    register_topic_access(
        Application._meta.label_lower, record_access(Application, _visible_applications)
    )
    enrollment_topics.connect(_matching_topic)


def application_changed(application, *, by):
    notify_changes((topic_for(application), LIST_TOPIC), by=by, kind="application")
