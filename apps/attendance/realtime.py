from django.dispatch import Signal

from apps.groups.models import Group
from apps.groups.policy import visible_groups
from apps.realtime.publish import notify_changed
from apps.realtime.topics import record_access, register_topic_access, topic_for, topic_for_record

PREFIX = "attendance.group"
absence_changed = Signal()


def register() -> None:
    register_topic_access(PREFIX, record_access(Group, visible_groups))


def attendance_topic(group):
    return topic_for(group, namespace=PREFIX)


def attendance_changed(group_id, *, by):
    notify_changed(topic_for_record(PREFIX, group_id), by=by, kind="attendance")
