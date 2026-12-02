"""Task ownership and contact-log access (Q-26)."""

from django.db.models import Q

from apps.accounts.models import User
from apps.accounts.roles import Role, can_act_as, is_admin
from apps.groups.models import Group
from apps.groups.policy import visible_groups
from apps.students.models import Student
from apps.students.policy import visible_students
from apps.waitlist.models import Application
from apps.waitlist.policy import can_see_waitlist

TASK_ROLES = tuple(Role)
INTERACTION_ROLES = (Role.ADMIN, Role.MANAGER, Role.SUPPORTER)


def can_assign_others(user):
    return can_act_as(user, Role.MANAGER)


def available_assignees(user):
    staff = User.objects.filter(is_active=True).order_by("last_name", "first_name", "username")
    return staff if can_assign_others(user) else staff.filter(pk=user.pk)


# ASSUMPTION(Q-26): assignees and authors retain access to their own tasks.
def visible_tasks(queryset, user):
    if can_assign_others(user):
        return queryset
    if can_act_as(user, *TASK_ROLES):
        return queryset.filter(Q(assignee=user) | Q(created_by=user))
    return queryset.none()


def can_change_task(user, task):
    return can_assign_others(user) or (
        can_act_as(user, *TASK_ROLES) and user.pk in (task.assignee_id, task.created_by_id)
    )


def linkable_students(user):
    return visible_students(Student.objects.all(), user)


def linkable_groups(user):
    return visible_groups(Group.objects.all(), user)


def linkable_applications(user):
    return Application.objects.all() if can_see_waitlist(user) else Application.objects.none()


def can_log_interaction(user):
    return can_act_as(user, *INTERACTION_ROLES)


def can_archive_interaction(user, record):
    return can_log_interaction(user) and (is_admin(user) or record.author_id == user.pk)
