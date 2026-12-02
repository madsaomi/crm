"""Invalidate task screens after commit, including the previous assignee's list."""

from apps.realtime.publish import notify_changes
from apps.realtime.topics import record_access, register_topic_access, topic_for

from .models import Task
from .policy import can_assign_others, visible_tasks

LIST_TOPIC = "tasks.list"


def personal_topic(user_id):
    return f"tasks.user.{user_id}"


def list_topic(user):
    return LIST_TOPIC if can_assign_others(user) else personal_topic(user.pk)


def _manager_access(user, key):
    return not key and can_assign_others(user)


def _personal_access(user, key):
    return key == str(user.pk)


def register():
    register_topic_access(LIST_TOPIC, _manager_access)
    register_topic_access("tasks.user", _personal_access)
    register_topic_access(Task._meta.label_lower, record_access(Task, visible_tasks))


def task_changed(task, *, by, previous=None):
    topics = {
        LIST_TOPIC,
        topic_for(task),
        personal_topic(task.assignee_id),
        personal_topic(task.created_by_id),
    }
    if previous is not None:
        topics.add(personal_topic(previous.assignee_id))
    notify_changes(topics, by=by, kind="task")


def tasks_created(tasks, *, by):
    # Newly created tasks have no open detail screens to invalidate.
    topics = {LIST_TOPIC, personal_topic(by.pk)}
    topics.update(personal_topic(task.assignee_id) for task in tasks)
    notify_changes(topics, by=by, kind="task")
