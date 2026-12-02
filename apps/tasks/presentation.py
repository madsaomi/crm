"""Build task rows without revealing a linked record outside the reader's scope."""

from django.db.models import Exists, OuterRef

from apps.groups.models import Group
from apps.groups.policy import visible_groups
from apps.students.models import Student
from apps.students.policy import visible_students
from apps.waitlist.policy import can_see_waitlist

from .models import Task


def with_related_records(tasks, user):
    return tasks.select_related(
        "assignee",
        "student",
        "group",
        "application__student",
        "application__direction",
        "application__level__direction",
    ).annotate(
        student_visible=Exists(
            visible_students(Student.all_objects.all(), user).filter(pk=OuterRef("student_id"))
        ),
        group_visible=Exists(
            visible_groups(Group.all_objects.all(), user).filter(pk=OuterRef("group_id"))
        ),
    )


def linked_record(task, user):
    if task.student_visible:
        return task.student
    if task.group_visible:
        return task.group
    if can_see_waitlist(user):
        return task.application
    return None


def history_withheld(user):
    # Historical links may predate a transfer to another teacher.
    return {} if can_see_waitlist(user) else {Task: {"student", "group", "application"}}
