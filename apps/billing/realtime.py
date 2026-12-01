from apps.groups.models import Group
from apps.realtime.publish import notify_changes
from apps.realtime.topics import (
    record_access,
    register_topic_access,
    topic_for,
    topic_for_page,
    topic_for_record,
)
from apps.students.models import Student

from .policy import can_see_money

STUDENT = "billing.student"
GROUP = "billing.group"
DEBTORS_PATH = "debtors/"


def _money_rows(queryset, user):
    return queryset if can_see_money(user) else queryset.none()


def _debtors_access(user, key):
    return can_see_money(user)


def debtors_topic():
    return topic_for_page(f"/{DEBTORS_PATH}")


def money_topic(obj):
    return topic_for(obj, namespace=f"billing.{obj._meta.model_name}")


def register():
    for prefix, model in ((STUDENT, Student), (GROUP, Group)):
        register_topic_access(prefix, record_access(model, _money_rows))
    register_topic_access(debtors_topic(), _debtors_access)


def money_changed(*, by, kind, students, group_id=None, balance=True):
    topics = [topic_for_record(STUDENT, student_id) for student_id in students]
    if group_id is not None:
        topics.append(topic_for_record(GROUP, group_id))
    if balance:
        topics.append(debtors_topic())
    notify_changes(topics, by=by, kind=kind)
