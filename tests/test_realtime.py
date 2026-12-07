"""Realtime transport, HTTP fragments and optimistic edits through the CRM."""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from channels.testing import WebsocketCommunicator
from django.conf import settings
from django.contrib.auth import HASH_SESSION_KEY, SESSION_KEY
from django.db import transaction
from django.test import Client
from django.urls import reverse

from apps.accounts.roles import Role
from apps.attendance import services as attendance
from apps.attendance.models import AttendanceStatus, Lesson
from apps.attendance.realtime import attendance_topic
from apps.billing import services as billing
from apps.billing.models import Discount, DiscountKind, Payment, PaymentMethod
from apps.billing.realtime import debtors_topic, money_topic
from apps.catalog.models import Branch
from apps.catchups import realtime as catchup_realtime
from apps.core.versions import VERSION_FIELD
from apps.groups.models import Group
from apps.realtime import presence, publish
from apps.realtime.topics import topic_for
from apps.students.models import Contact, ContactKind
from apps.waitlist import realtime as waitlist_realtime
from config.asgi import application

from . import test_billing, test_waitlist
from .test_billing import SEPTEMBER
from .test_students import STUDENT_FIELDS, management

billing_world = test_billing.world
waitlist_world = test_waitlist.world


def signed_in(user):
    client = Client()
    client.force_login(user)
    return client


@asynccontextmanager
async def socket(topic, *, client=None, origin=b"http://localhost"):
    headers = [(b"origin", origin)]
    if client is not None:
        cookie = client.cookies[settings.SESSION_COOKIE_NAME].OutputString().split(";", 1)[0]
        headers.append((b"cookie", cookie.encode()))
    communicator = WebsocketCommunicator(application, f"/ws/realtime/{topic}/", headers=headers)
    try:
        connected, _ = await communicator.connect()
        yield communicator, connected
    finally:
        await communicator.disconnect()


@pytest.mark.django_db(transaction=True)
def test_subscription_uses_sessions_origin_and_page_scope(billing_world):
    world = billing_world
    group = world["group"]
    manager = signed_in(world["manager"])
    teacher = signed_in(world["teacher"])
    other_teacher = signed_in(world["other_teacher"])
    supporter = signed_in(world["supporter"])
    student = world["student"]()
    world["enrol"](student)

    async def scenario():
        for topic, client, expected in (
            (topic_for(group), None, False),
            ("unknown.group.1", manager, False),
            (topic_for(group), other_teacher, False),
            (attendance_topic(group), other_teacher, False),
            (attendance_topic(group), teacher, True),
            (topic_for(student), other_teacher, False),
            (topic_for(student), teacher, True),
            (money_topic(student), teacher, False),
            (money_topic(student), supporter, False),
            (money_topic(student), manager, True),
            (debtors_topic(), teacher, False),
            (debtors_topic(), manager, True),
        ):
            async with socket(topic, client=client) as (_, connected):
                assert connected == expected
        async with socket(topic_for(group), client=manager, origin=b"http://other.invalid") as (
            _,
            connected,
        ):
            assert not connected

    async_to_sync(scenario)()


@pytest.mark.django_db(transaction=True)
def test_waitlist_and_catchup_subscriptions_use_read_roles(waitlist_world):
    world = waitlist_world
    application = world["application"]()
    readers = [signed_in(world[role]) for role in ("admin", "manager", "supporter")]
    teacher = signed_in(world["teacher"])
    topics = (
        topic_for(application),
        waitlist_realtime.LIST_TOPIC,
        waitlist_realtime.MATCHING_TOPIC,
        catchup_realtime.LIST_TOPIC,
        catchup_realtime.QUEUE_TOPIC,
        catchup_realtime.student_topic(application.student_id),
    )

    async def scenario():
        for topic in topics:
            for client in (*readers, teacher, None):
                async with socket(topic, client=client) as (_, connected):
                    assert connected == (client in readers)

    async_to_sync(scenario)()


@pytest.mark.django_db(transaction=True)
def test_presence_omits_self_shows_editing_and_removes_disconnected(billing_world):
    world = billing_world
    topic = attendance_topic(world["group"])
    teacher = signed_in(world["teacher"])
    manager = signed_in(world["manager"])

    async def scenario():
        async with socket(topic, client=teacher) as (reader, connected):
            assert connected
            await reader.send_json_to({"action": "join"})
            assert await reader.receive_json_from() == {"type": "presence", "people": []}
            async with socket(topic, client=manager) as (writer, connected):
                assert connected
                await writer.send_json_to({"action": "editing", "area": "attendance"})
                assert await reader.receive_json_from() == {
                    "type": "presence",
                    "people": [
                        {"name": str(world["manager"]), "editing": True, "attendance": True}
                    ],
                }
                assert await writer.receive_json_from() == {
                    "type": "presence",
                    "people": [
                        {"name": str(world["teacher"]), "editing": False, "attendance": False}
                    ],
                }
            assert await reader.receive_json_from() == {"type": "presence", "people": []}

    async_to_sync(scenario)()


def test_presence_heartbeat_extends_expiration(monkeypatch):
    now = 0
    monkeypatch.setattr(presence, "time", lambda: now)
    update_room = async_to_sync(presence.update_room)
    member = '{"name": "Aysulu"}'

    assert update_room("test.room", current=member) == [{"name": "Aysulu"}]
    now += 25
    update_room("test.room", previous=member, current=member)
    now += 59
    assert update_room("test.room") == [{"name": "Aysulu"}]
    now += 1
    assert update_room("test.room") == []


@pytest.mark.django_db(transaction=True)
def test_malformed_and_unknown_messages_are_ignored(billing_world):
    topic = attendance_topic(billing_world["group"])
    client = signed_in(billing_world["teacher"])

    async def scenario():
        async with socket(topic, client=client) as (peer, connected):
            assert connected
            await peer.send_json_to("just a string")
            await peer.send_json_to({"action": "bogus"})
            assert await peer.receive_nothing(timeout=0.1)

    async_to_sync(scenario)()


@pytest.mark.django_db(transaction=True)
def test_ping_keeps_the_seat_and_answers_presence(billing_world):
    topic = attendance_topic(billing_world["group"])
    client = signed_in(billing_world["teacher"])

    async def scenario():
        async with socket(topic, client=client) as (peer, connected):
            assert connected
            # No seat yet: a ping only raises the subscription and stays quiet.
            await peer.send_json_to({"action": "ping"})
            assert await peer.receive_nothing(timeout=0.1)
            await peer.send_json_to({"action": "join"})
            assert await peer.receive_json_from() == {"type": "presence", "people": []}
            # With a seat, a ping answers the roster again.
            await peer.send_json_to({"action": "ping"})
            assert await peer.receive_json_from() == {"type": "presence", "people": []}

    async_to_sync(scenario)()


@pytest.mark.django_db(transaction=True)
def test_a_tampered_session_closes_the_socket(billing_world):
    topic = attendance_topic(billing_world["group"])

    @database_sync_to_async
    def tamper(client, key, value):
        session = client.session
        session[key] = value
        session.save()

    clients = {key: signed_in(billing_world["teacher"]) for key in (SESSION_KEY, HASH_SESSION_KEY)}

    async def refused(client, key):
        async with socket(topic, client=client) as (peer, connected):
            assert connected
            await tamper(client, key, "tampered")
            await peer.send_json_to({"action": "join"})
            return await peer.receive_output()

    async def scenario():
        for key, client in clients.items():
            assert await refused(client, key) == {"type": "websocket.close", "code": 4403}

    async_to_sync(scenario)()


@pytest.mark.django_db(transaction=True)
def test_presence_changed_without_a_seat_is_quiet_and_a_lost_user_closes(billing_world):
    world = billing_world
    topic = attendance_topic(world["group"])
    client = signed_in(world["teacher"])
    layer = publish.get_channel_layer()

    @database_sync_to_async
    def tamper():
        session = client.session
        session[HASH_SESSION_KEY] = "tampered"
        session.save()

    async def scenario():
        async with socket(topic, client=client) as (peer, connected):
            assert connected
            # No seat yet: the notice finds nothing to send.
            await layer.group_send(topic, {"type": "presence.changed"})
            assert await peer.receive_nothing(timeout=0.1)
            await peer.send_json_to({"action": "join"})
            assert await peer.receive_json_from() == {"type": "presence", "people": []}
            await tamper()
            await layer.group_send(topic, {"type": "presence.changed"})
            assert await peer.receive_output() == {"type": "websocket.close", "code": 4403}

    async_to_sync(scenario)()


@pytest.mark.django_db(transaction=True)
def test_open_socket_checks_scope_again_before_delivering_events(billing_world):
    world = billing_world
    teacher = signed_in(world["teacher"])
    group = world["group"]
    topic = attendance_topic(group)

    @database_sync_to_async
    def assign_another_teacher():
        Group.objects.filter(pk=group.pk).update(teacher=world["other_teacher"])
        publish.notify_changed(topic, by=world["manager"], kind="attendance")

    async def scenario():
        async with socket(topic, client=teacher) as (peer, connected):
            assert connected
            await assign_another_teacher()
            assert await peer.receive_output() == {"type": "websocket.close", "code": 4403}

    async_to_sync(scenario)()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kind", ["attendance", "payment", "enrollment", "charge"])
def test_services_publish_only_metadata_after_commit_and_silence_after_rollback(
    billing_world, kind
):
    world = billing_world
    group = world["group"]
    manager = signed_in(world["manager"])
    student = world["student"]()
    enrollment = world["enrol"](student) if kind != "enrollment" else None
    lesson = Lesson.objects.filter(group=group).first()
    topic = {
        "attendance": attendance_topic(group),
        "payment": money_topic(student),
        "enrollment": topic_for(group),
        "charge": debtors_topic(),
    }[kind]

    def change():
        actor = world["manager"]
        if kind == "attendance":
            attendance.set_attendance(lesson, enrollment, status=AttendanceStatus.PRESENT, by=actor)
        elif kind == "payment":
            billing.register_payment(
                student, amount=470_000, paid_on=SEPTEMBER, method=PaymentMethod.CASH, by=actor
            )
        elif kind == "enrollment":
            world["enrol"](student)
        else:
            billing.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=actor)

    @database_sync_to_async
    def submit(*, rollback):
        with transaction.atomic():
            change()
            assert len(transaction.get_connection().run_on_commit) == 1
            transaction.set_rollback(rollback)

    async def scenario():
        async with socket(topic, client=manager) as (subscriber, connected):
            assert connected
            await submit(rollback=True)
            assert await subscriber.receive_nothing(timeout=0.1)
            await submit(rollback=False)
            assert await subscriber.receive_json_from() == {
                "type": "changed",
                "topic": topic,
                "kind": kind,
                "origin": "",  # no browser tab behind a service call
            }
            assert await subscriber.receive_nothing(timeout=0.1)

    async_to_sync(scenario)()


@pytest.mark.django_db(transaction=True)
def test_channel_failure_does_not_break_payment(billing_world, monkeypatch, caplog):
    world = billing_world
    student = world["student"]()
    layer = publish.get_channel_layer()
    monkeypatch.setattr(layer, "group_send", AsyncMock(side_effect=ConnectionError("Redis down")))

    payment = billing.register_payment(
        student, amount=1_000, paid_on=SEPTEMBER, method=PaymentMethod.CASH, by=world["manager"]
    )

    assert Payment.objects.filter(pk=payment.pk, amount=1_000).exists()
    assert "Could not publish realtime change" in caplog.text


def opened_version(client, url):
    response = client.get(url)
    assert response.status_code == 200
    assert f'name="{VERSION_FIELD}"' in response.content.decode()
    return response.context["form"].initial[VERSION_FIELD]


def assert_conflict(response, editor):
    assert response.status_code == 200
    [error] = response.context["form"].non_field_errors().as_data()
    assert error.code == "stale_record"
    assert error.params["who"] == str(editor)
    assert error.params["when"]


@pytest.mark.django_db
def test_student_second_save_preserves_first_editor_and_submitted_form(billing_world):
    world = billing_world
    student = world["student"]()
    first = signed_in(world["manager"])
    second = signed_in(world["admin"])
    url = reverse("students:student_update", args=[student.pk])
    first_version = opened_version(first, url)
    second_version = opened_version(second, url)
    data = {**STUDENT_FIELDS, **management(total=0)}

    assert (
        first.post(url, {**data, VERSION_FIELD: first_version, "note": "First"}).status_code == 302
    )
    response = second.post(url, {**data, VERSION_FIELD: second_version, "note": "Second"})

    assert_conflict(response, world["manager"])
    assert response.context["form"]["note"].value() == "Second"
    assert response.context["form"][VERSION_FIELD].value() == second_version
    student.refresh_from_db()
    assert student.note == "First"
    assert student.history.first().history_user == world["manager"]


@pytest.mark.django_db
def test_payment_cancellation_form_cannot_overwrite_first_cancellation(billing_world):
    world = billing_world
    payment = billing.register_payment(
        world["student"](),
        amount=1_000,
        paid_on=SEPTEMBER,
        method=PaymentMethod.CASH,
        by=world["manager"],
    )
    first = signed_in(world["manager"])
    second = signed_in(world["admin"])
    url = reverse("billing:payment_archive", args=[payment.pk])
    first_version = opened_version(first, url)
    second_version = opened_version(second, url)

    assert (
        first.post(url, {VERSION_FIELD: first_version, "archive_reason": "First"}).status_code
        == 302
    )
    response = second.post(url, {VERSION_FIELD: second_version, "archive_reason": "Second"})

    assert_conflict(response, world["manager"])
    payment.refresh_from_db()
    assert payment.is_archived and payment.archive_reason == "First"


@pytest.mark.django_db
def test_student_archived_since_opening_reports_a_conflict(billing_world):
    world = billing_world
    student = world["student"]()
    client = signed_in(world["manager"])
    url = reverse("students:student_update", args=[student.pk])
    version = opened_version(client, url)
    student.archive(by=world["admin"])

    response = client.post(
        url, {**STUDENT_FIELDS, **management(total=0), VERSION_FIELD: version, "note": "New"}
    )

    assert_conflict(response, world["admin"])
    student.refresh_from_db()
    assert student.is_archived and not student.note


@pytest.mark.django_db
def test_discount_first_creation_invalidates_another_new_form(billing_world):
    world = billing_world
    enrollment = world["enrol"](world["student"]())
    url = reverse("billing:enrollment_discount", args=[enrollment.pk])
    manager = signed_in(world["manager"])
    admin = signed_in(world["admin"])
    first = opened_version(manager, url)
    second = opened_version(admin, url)

    assert manager.post(url, {VERSION_FIELD: first, "kind": DiscountKind.FAMILY}).status_code == 302
    response = admin.post(url, {VERSION_FIELD: second, "kind": DiscountKind.STAFF_RELATIVE})

    assert_conflict(response, world["manager"])
    assert Discount.objects.get(enrollment=enrollment).kind == DiscountKind.FAMILY


@pytest.mark.django_db
def test_stale_inline_contact_refuses_entire_edit(billing_world):
    world = billing_world
    student = world["student"]()
    contact = Contact.objects.create(student=student, kind=ContactKind.OWN, phone="901234567")
    client = signed_in(world["manager"])
    url = reverse("students:student_update", args=[student.pk])
    page = client.get(url)
    version = page.context["form"].initial[VERSION_FIELD]
    contact_version = page.context["formset"].forms[0].initial[VERSION_FIELD]
    contact.phone = "929876543"
    contact.save_as(world["admin"])

    response = client.post(
        url,
        {
            **STUDENT_FIELDS,
            **management(total=1, initial=1),
            VERSION_FIELD: version,
            "contacts-0-id": contact.pk,
            "contacts-0-kind": ContactKind.OWN,
            "contacts-0-phone": "937000000",
            f"contacts-0-{VERSION_FIELD}": contact_version,
            "note": "Keep this in the form only",
        },
    )

    assert_conflict(response, world["admin"])
    contact.refresh_from_db()
    student.refresh_from_db()
    assert contact.phone == "929876543" and not student.note


@pytest.mark.django_db
def test_django_admin_change_form_checks_version(make_user):
    first = make_user("first", Role.ADMIN, is_staff=True, is_superuser=True)
    second = make_user("second", Role.ADMIN, is_staff=True, is_superuser=True)
    branch = Branch.objects.create(name="Campus")
    url = reverse("admin:catalog_branch_change", args=[branch.pk])
    old_client, new_client = signed_in(first), signed_in(second)
    page = old_client.get(url)
    assert f'name="{VERSION_FIELD}"' in page.content.decode()
    version = page.context["adminform"].form.initial[VERSION_FIELD]

    assert new_client.post(url, {VERSION_FIELD: version, "name": "New"}).status_code == 302
    response = old_client.post(url, {VERSION_FIELD: version, "name": "Old"})

    assert response.status_code == 200
    [error] = response.context["adminform"].form.non_field_errors().as_data()
    assert error.code == "stale_record" and error.params["who"] == str(second)
    branch.refresh_from_db()
    assert branch.name == "New"


@pytest.mark.django_db
def test_card_topics_and_htmx_fragment_urls_keep_http_permissions(billing_world):
    world = billing_world
    teacher = signed_in(world["teacher"])
    manager = signed_in(world["manager"])
    student = world["student"]()
    enrollment = world["enrol"](student)
    group = world["group"]
    url = enrollment.get_absolute_url()
    html = manager.get(url).content.decode()

    assert f'data-presence-topic="{topic_for(enrollment)}"' in html
    assert f'hx-get="{url}"' in html and 'hx-select="#student-billing > *"' in html
    assert f"realtime:{money_topic(student)}" in html
    partial = {
        "HTTP_HX_REQUEST": "true",
        "HTTP_HX_TARGET": "student-billing",
        "HTTP_X_CRM_LIVE": "1",
    }
    fragment = manager.get(url, **partial)
    assert fragment.status_code == 200
    html = fragment.content.decode().strip()
    assert html.startswith('<section id="student-billing"')
    assert "private, no-store" in fragment["Cache-Control"]
    assert teacher.get(url, **partial).status_code == 404
    html = teacher.get(url).content.decode()
    assert enrollment.contract_number not in html and "student-billing" not in html
    assert signed_in(world["other_teacher"]).get(url).status_code == 404

    sheet = reverse("attendance:group_attendance", args=[group.pk]) + "?month=2026-09"
    assert f'hx-get="{sheet}"' in teacher.get(sheet).content.decode()
    debtors = reverse("billing:debtor_list") + "?debt=500000"
    assert f'hx-get="{debtors}"' in manager.get(debtors).content.decode()


@pytest.mark.django_db
def test_live_attendance_sheet_keeps_lesson_and_cell_popup_bindings(billing_world):
    world = billing_world
    enrollment = world["enrol"](world["student"]())
    manager = signed_in(world["manager"])
    url = reverse("attendance:group_attendance", args=[enrollment.group_id]) + "?month=2026-09"
    page = manager.get(url)
    fragment = manager.get(
        url, HTTP_HX_REQUEST="true", HTTP_HX_TARGET="attendance-sheet", HTTP_X_CRM_LIVE="1"
    )

    assert page.status_code == fragment.status_code == 200
    lesson = page.context["lessons"][0]
    for response in (page, fragment):
        html = response.content.decode()
        assert 'hx-swap="innerHTML settle:0ms"' in html
        assert 'hx-disinherit="hx-select hx-swap"' in html
        assert 'x-data="popupMenu()" x-bind="root"' in html
        assert 'hx-target="closest td" hx-swap="outerHTML settle:0ms"' in html
        for prefix in (f"lesson-{lesson.pk}", f"cell-{enrollment.pk}-{lesson.pk}"):
            assert f'id="{prefix}-trigger" x-ref="trigger" x-bind="trigger"' in html
            assert f'id="{prefix}-menu" x-ref="menu" x-bind="menu" x-cloak' in html
