from apps.attendance.realtime import absence_changed
from apps.realtime.publish import notify_changes
from apps.realtime.topics import record_access, register_topic_access, topic_for_record
from apps.students.models import Student
from apps.students.policy import visible_students

from .policy import can_see_catchups

LIST_TOPIC = "catchups.list"
QUEUE_TOPIC = "catchups.queue"
STUDENT_PREFIX = "catchups.student"


def student_topic(student_id):
    return topic_for_record(STUDENT_PREFIX, student_id)


def _read_access(user, key):
    return can_see_catchups(user)


def _visible_students(queryset, user):
    return visible_students(queryset, user) if can_see_catchups(user) else queryset.none()


def _refresh_absences(sender, *, student_id, by, **kwargs):
    notify_changes((QUEUE_TOPIC, student_topic(student_id)), by=by, kind="attendance")


def register() -> None:
    register_topic_access(LIST_TOPIC, _read_access)
    register_topic_access(QUEUE_TOPIC, _read_access)
    register_topic_access(STUDENT_PREFIX, record_access(Student, _visible_students))
    absence_changed.connect(_refresh_absences)


def catchup_changed(catchup, *, by):
    notify_changes(
        (LIST_TOPIC, QUEUE_TOPIC, student_topic(catchup.student_id)), by=by, kind="catchup"
    )
