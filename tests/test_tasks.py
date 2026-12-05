"""Staff tasks (task 18): rules, rights by role, periods, screens and the home page."""

import datetime

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.core.versions import EditVersion, record_version
from apps.tasks import services
from apps.tasks.models import Task, TaskStatus
from apps.tasks.policy import visible_tasks
from tests import test_catchups as tc

pytestmark = pytest.mark.django_db

world = tc.world
TODAY = timezone.localdate()
DAY = datetime.timedelta(days=1)


def new_task(world, *, by=None, assignee=None, due=TODAY, **fields):
    by = by or world["manager"]
    return services.save_task(
        Task(
            title=fields.pop("title", "Позвонить родителям"),
            assignee=assignee or by,
            due_date=due,
            **fields,
        ),
        by=by,
    )


def test_at_most_one_linked_record(world):
    with pytest.raises(ValidationError):
        new_task(world, student=world["student"], group=world["group"])
    assert new_task(world, student=world["student"]).student == world["student"]


def test_author_is_the_creator_and_only_managers_assign_others(world):
    task = new_task(world, by=world["manager"], assignee=world["teacher"])
    assert (task.created_by, task.assignee) == (world["manager"], world["teacher"])
    with pytest.raises(ValidationError):
        new_task(world, by=world["teacher"], assignee=world["supporter"])
    assert new_task(world, by=world["supporter"]).assignee == world["supporter"]


def test_who_sees_which_tasks(world):
    own = new_task(world, by=world["teacher"])
    given = new_task(world, by=world["manager"], assignee=world["teacher"])
    other = new_task(world, by=world["manager"], assignee=world["supporter"])
    seen = set(visible_tasks(Task.objects.all(), world["teacher"]))
    assert seen == {own, given}
    assert set(visible_tasks(Task.objects.all(), world["manager"])) == {own, given, other}


def test_close_needs_a_result_and_the_right_person(world):
    task = new_task(world, by=world["manager"], assignee=world["teacher"])
    with pytest.raises(ValidationError):
        services.close_task(task, by=world["teacher"], result="  ")
    with pytest.raises(PermissionDenied):
        services.close_task(task, by=world["supporter"], result="Позвонил")
    done = services.close_task(task, by=world["teacher"], result="Позвонил, придут в пятницу")
    assert (done.status, done.done_by) == (TaskStatus.DONE, world["teacher"])
    again = services.reopen_task(done, by=world["manager"])
    assert (again.status, again.done_at, again.result) == (
        TaskStatus.OPEN,
        None,
        "Позвонил, придут в пятницу",
    )


def test_an_archived_task_is_not_edited(world):
    """A POST with record_version cannot edit a task in the archive (audit 3)."""
    task = new_task(world)
    services.archive_task(task, by=world["manager"])
    version = EditVersion(record_version(task))
    task.title = "Правка архивной"

    with pytest.raises(ValidationError):
        services.save_task(task, by=world["manager"], version=version)

    assert Task.all_objects.get(pk=task.pk).title != "Правка архивной"


def test_a_stale_edit_is_refused(world):
    task = new_task(world)
    version = EditVersion(record_version(task))
    task.title = "Первое изменение"
    services.save_task(task, by=world["manager"])
    stale = Task.objects.get(pk=task.pk)
    stale.title = "Второе изменение"
    with pytest.raises(ValidationError):
        services.save_task(stale, by=world["manager"], version=version)
    assert Task.objects.get(pk=task.pk).title == "Первое изменение"


@pytest.mark.parametrize(
    "tab,expected",
    [
        ("overdue", "Задача-вчера"),
        ("today", "Задача-сегодня"),
        ("soon", "Задача-скоро"),
        ("done", "Задача-сделана"),
    ],
)
def test_periods(client, world, tab, expected):
    new_task(world, title="Задача-вчера", due=TODAY - DAY)
    new_task(world, title="Задача-сегодня")
    new_task(world, title="Задача-скоро", due=TODAY + 3 * DAY)
    services.close_task(
        new_task(world, title="Задача-сделана"), by=world["manager"], result="Готово"
    )
    client.force_login(world["manager"])
    html = client.get(reverse("tasks:task_list"), {"tab": tab}).content.decode()
    titles = {"Задача-вчера", "Задача-сегодня", "Задача-скоро", "Задача-сделана"}
    assert expected in html
    for other in titles - {expected}:
        assert f">{other}<" not in html


def test_screens_open_for_every_role(client, world):
    for key in ("admin", "manager", "teacher", "supporter"):
        task = new_task(world, by=world[key], title=f"Задача {key}")
        client.force_login(world[key])
        for url in (
            reverse("tasks:task_list"),
            reverse("tasks:task_create"),
            task.get_absolute_url(),
            reverse("tasks:task_update", args=[task.pk]),
            reverse("tasks:task_close", args=[task.pk]),
        ):
            assert client.get(url).status_code == 200, (key, url)


def test_teacher_cannot_open_or_link_what_they_may_not_see(client, world, make_user):
    others = new_task(world, by=world["manager"], assignee=world["supporter"])
    stranger = tc.Student.objects.create(last_name="Чужой", first_name="Ученик")
    client.force_login(world["teacher"])
    assert client.get(others.get_absolute_url()).status_code == 404
    response = client.post(
        reverse("tasks:task_create"),
        {
            "title": "Чужой",
            "assignee": world["teacher"].pk,
            "due_date": TODAY.isoformat(),
            "student": stranger.pk,
        },
    )
    assert response.status_code == 200 and not Task.objects.filter(title="Чужой").exists()


def test_home_shows_my_tasks_and_the_overdue_count(client, world):
    new_task(world, title="Просроченная", due=TODAY - DAY, by=world["teacher"])
    new_task(world, title="Не моя", by=world["manager"])
    client.force_login(world["teacher"])
    html = client.get(reverse("dashboard:home"), HTTP_ACCEPT_LANGUAGE="ru").content.decode()
    assert "Мои задачи" in html and "Просроченная" in html and "Не моя" not in html
    assert "Просроченные задачи" in html


def test_card_regions_list_open_tasks_with_a_prefilled_new_task(client, world):
    new_task(world, title="По ученику", student=world["student"])
    client.force_login(world["manager"])
    html = client.get(world["student"].get_absolute_url()).content.decode()
    assert "По ученику" in html
    assert f"{reverse('tasks:task_create')}?student={world['student'].pk}" in html


def test_list_queries_do_not_grow(client, world):
    client.force_login(world["manager"])
    url = reverse("tasks:task_list")

    def count():
        with CaptureQueriesContext(connection) as ctx:
            client.get(url)
        return len(ctx.captured_queries)

    new_task(world, student=world["student"])
    before = count()
    for i in range(6):
        new_task(world, title=f"Ещё {i}", student=world["student"])
    assert count() == before
