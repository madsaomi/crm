"""The applications board (task 21): columns, rights, moves and their rules."""

import datetime

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.core.versions import record_version
from apps.waitlist import services
from apps.waitlist.models import Application, ApplicationStatus
from tests import test_catchups as tc

pytestmark = pytest.mark.django_db

world = tc.world
BOARD = "waitlist:application_board"


def application(world, **fields):
    return Application.objects.create(
        student=fields.pop("student", world["student"]),
        direction=world["group"].direction,
        **fields,
    )


def columns(client):
    response = client.get(reverse(BOARD), HTTP_ACCEPT_LANGUAGE="ru")
    assert response.status_code == 200
    return {
        str(c["label"]): [card["application"].pk for card in c["cards"]]
        for c in response.context["columns"]
    }


def test_board_groups_applications_by_status_and_hides_old_closed_ones(client, world):
    new = application(world)
    waiting = application(world, student=world["behind"], status=ApplicationStatus.WAITING)
    old = application(world, status=ApplicationStatus.DECLINED, status_reason="Дорого")
    Application.objects.filter(pk=old.pk).update(
        updated_at=timezone.now() - datetime.timedelta(days=40)
    )
    client.force_login(world["manager"])
    board = columns(client)
    assert board["Новая"] == [new.pk]
    assert board["Ждёт группу"] == [waiting.pk]
    assert board["Отказ"] == []


def test_rights(client, world):
    application(world)
    client.force_login(world["teacher"])
    assert client.get(reverse(BOARD)).status_code == 403
    client.force_login(world["supporter"])
    html = client.get(reverse(BOARD)).content.decode()
    assert 'draggable="true"' not in html and 'role="menu"' not in html
    client.force_login(world["manager"])
    assert 'draggable="true"' in client.get(reverse(BOARD)).content.decode()


def test_drop_moves_at_once_and_refuses_a_stale_version(client, world):
    item = application(world)
    client.force_login(world["manager"])
    url = reverse("waitlist:application_move", args=[item.pk])
    version = record_version(item)
    response = client.post(url, {"status": "tested", "record_version": version})
    assert response.status_code == 204
    item.refresh_from_db()
    assert item.status == ApplicationStatus.TESTED
    stale = client.post(url, {"status": "waiting", "record_version": version})
    assert stale.status_code == 400
    item.refresh_from_db()
    assert item.status == ApplicationStatus.TESTED


def test_drop_on_postponed_or_declined_opens_the_reason_form(client, world):
    item = application(world)
    client.force_login(world["manager"])
    response = client.post(
        reverse("waitlist:application_move", args=[item.pk]), {"status": "postponed"}
    )
    assert response.status_code == 204
    assert response["HX-Redirect"].startswith(
        reverse("waitlist:application_status", args=[item.pk])
    )
    item.refresh_from_db()
    assert item.status == ApplicationStatus.NEW


def test_reason_form_requires_the_reason_and_the_date(client, world):
    item = application(world)
    client.force_login(world["manager"])
    url = reverse("waitlist:application_status", args=[item.pk]) + "?to=postponed"
    assert client.get(url).status_code == 200
    data = {"status": "postponed", "record_version": record_version(item)}
    refused = client.post(url, data)
    assert refused.status_code == 200 and refused.context["form"].errors
    done = client.post(
        url, {**data, "status_reason": "Уехали на лето", "contact_after": "2026-09-01"}
    )
    assert done.status_code == 302
    item.refresh_from_db()
    assert (item.status, item.status_reason, item.contact_after) == (
        ApplicationStatus.POSTPONED,
        "Уехали на лето",
        datetime.date(2026, 9, 1),
    )


def test_enrolled_and_unknown_targets_are_refused(world):
    item = application(world)
    with pytest.raises(ValidationError):
        services.change_status(item, status="enrolled", by=world["manager"])
    Application.objects.filter(pk=item.pk).update(status=ApplicationStatus.ENROLLED)
    with pytest.raises(ValidationError):
        services.change_status(item, status="waiting", by=world["manager"])


def test_board_queries_do_not_grow(client, world):
    client.force_login(world["manager"])

    def count():
        with CaptureQueriesContext(connection) as ctx:
            client.get(reverse(BOARD))
        return len(ctx.captured_queries)

    application(world)
    before = count()
    for i in range(6):
        student = tc.Student.objects.create(last_name="Новиков", first_name=f"Ученик{i}")
        application(world, student=student)
    assert count() == before
