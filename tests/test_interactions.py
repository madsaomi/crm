from datetime import date, timedelta
from unittest.mock import AsyncMock

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.accounts.roles import Role
from apps.catalog.models import Direction
from apps.realtime import publish
from apps.realtime.topics import can_access_topic
from apps.students.models import Student
from apps.tasks.interaction_cards import FEED_ID, interaction_region
from apps.tasks.models import Interaction, Task
from apps.tasks.services import log_interaction
from apps.waitlist.models import Application

pytestmark = pytest.mark.django_db

LIVE = {"HX-Request": "true", "X-CRM-Live": "1", "HX-Target": FEED_ID}
ENTRY = {"kind": "message", "direction": "out", "summary": "Sent the timetable"}


@pytest.fixture
def application():
    student = Student.objects.create(last_name="Karimov", first_name="Amir")
    direction = Direction.objects.create(name="Math")
    return Application.objects.create(student=student, direction=direction)


@pytest.mark.parametrize("role", [Role.ADMIN, Role.MANAGER, Role.SUPPORTER])
def test_add_on_application_and_show_on_student_card(client, make_user, application, role):
    actor = make_user(role=role)
    client.force_login(actor)
    response = client.post(
        reverse("tasks:interaction_add", args=["application", application.pk]),
        ENTRY,
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert ENTRY["summary"] in response.content.decode()
    row = Interaction.objects.get()
    assert (row.author, row.application, row.student) == (actor, application, application.student)
    assert row.history.first().history_user_id == actor.pk
    assert not Task.objects.exists()

    for host in (application, application.student):
        page = client.get(host.get_absolute_url())
        assert page.status_code == 200
        assert b'id="interaction-feed"' in page.content
        response = client.get(host.get_absolute_url(), headers=LIVE)
        assert response.status_code == 200
        if isinstance(host, Application):
            assert ENTRY["summary"] in response.content.decode()
        else:
            timeline = client.get(reverse("students:student_timeline", args=[host.pk]))
            assert ENTRY["summary"] in timeline.content.decode()
            assert ENTRY["summary"] not in response.content.decode()
        assert b"innerHTML settle:0ms" in response.content
        topic = f"interactions.{host._meta.model_name}.{host.pk}"
        assert topic in response.content.decode()
        assert can_access_topic(actor, topic)
    other = Application.objects.create(student=application.student, direction=application.direction)
    other_feed = client.get(other.get_absolute_url(), headers=LIVE).content.decode()
    assert ENTRY["summary"] not in other_feed


def test_teacher_has_neither_feed_nor_history_nor_write_access(client, make_user, application):
    teacher = make_user(role=Role.TEACHER)
    client.force_login(teacher)
    for host in (application, application.student):
        assert interaction_region(host, teacher) is None
        assert not can_access_topic(teacher, f"interactions.{host._meta.model_name}.{host.pk}")
        url = reverse("tasks:interaction_add", args=[host._meta.model_name, host.pk])
        assert client.post(url, ENTRY).status_code == 403
    assert not Interaction.objects.exists()


def test_followup_is_atomic_and_notified_after_commit(
    client, make_user, application, django_capture_on_commit_callbacks, monkeypatch
):
    actor = make_user(role=Role.SUPPORTER)
    client.force_login(actor)
    layer = AsyncMock()
    monkeypatch.setattr(publish, "get_channel_layer", lambda: layer)
    url = reverse("tasks:interaction_add", args=["application", application.pk])
    fields = {**ENTRY, "create_task": "on", "followup_due_date": "2026-12-05"}
    for invalid in ({"next_step": ""}, {"next_step": "x" * 201}, {"followup_due_date": ""}):
        with django_capture_on_commit_callbacks(execute=True):
            response = client.post(url, {**fields, **invalid}, headers={"HX-Request": "true"})
        assert response.status_code == 200
        assert b'role="alert"' in response.content
        assert not Interaction.objects.exists()
        assert not Task.objects.exists()
        layer.group_send.assert_not_called()

    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(url, {**fields, "next_step": "Call back"})
        assert response.status_code == 302
        layer.group_send.assert_not_called()
    topics = {call.args[0] for call in layer.group_send.await_args_list}
    assert {
        f"interactions.application.{application.pk}",
        f"interactions.student.{application.student_id}",
    } <= topics
    task = Task.objects.get()
    assert (task.student, task.application, task.assignee, task.title, task.due_date) == (
        application.student,
        None,
        actor,
        "Call back",
        date(2026, 12, 5),
    )


def test_application_must_belong_to_student(make_user, application):
    with pytest.raises(ValidationError):
        log_interaction(
            actor=make_user(role=Role.ADMIN),
            student=Student.objects.create(first_name="Other", last_name="Student"),
            application=application,
            at=timezone.now(),
            **ENTRY,
        )
    assert not Interaction.objects.exists()


def test_archive_is_scoped_to_parent_and_author_or_admin(client, make_user, application):
    actor = make_user("author", Role.SUPPORTER)
    row = log_interaction(actor=actor, student=application.student, at=timezone.now(), **ENTRY)
    client.force_login(make_user("colleague", Role.MANAGER))
    url = reverse("tasks:interaction_archive", args=["student", application.student.pk, row.pk])
    assert client.post(url).status_code == 403
    client.force_login(actor)
    other_url = reverse("tasks:interaction_archive", args=["application", application.pk, row.pk])
    assert client.post(other_url).status_code == 404
    response = client.post(url, headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert response.headers["HX-Trigger-After-Swap"] == "student-timeline-changed"
    assert not Interaction.objects.exists()
    assert Interaction.all_objects.get().archived_by_id == actor.pk


def test_recent_feed_is_ordered_and_query_count_is_constant(client, make_user, application):
    actor = make_user(role=Role.ADMIN)
    client.force_login(actor)
    at = timezone.now()

    def add(i):
        Interaction.objects.create(
            student=application.student,
            application=application,
            author=actor,
            kind="call",
            direction="in",
            summary=f"Conversation {i:02d}.",
            at=at - timedelta(hours=i),
        )

    def page():
        with CaptureQueriesContext(connection) as queries:
            html = client.get(application.get_absolute_url(), headers=LIVE).content.decode()
        return len(queries), html

    add(0)
    page()
    before, _ = page()
    for i in range(1, 22):
        add(i)
    after, html = page()
    assert before == after
    assert html.index("Conversation 00.") < html.index("Conversation 19.")
    assert "Conversation 20." not in html
