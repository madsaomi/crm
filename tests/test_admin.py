import datetime
from types import SimpleNamespace

import pytest
from django.contrib.admin import helpers
from django.contrib.admin.sites import AdminSite
from django.urls import reverse

from apps.accounts.roles import Role
from apps.groups.admin import GroupAdmin, RoomBookingAdmin
from apps.groups.models import Group, RoomBooking
from tests.test_groups import make_group
from tests.test_groups import world as groups_world  # noqa: F401
from tests.testapp.models import Note

pytestmark = pytest.mark.django_db

NOTE_CHANGELIST = "admin:testapp_note_changelist"


@pytest.fixture
def superuser_client(client, make_user):
    client.force_login(make_user("root", Role.ADMIN, is_staff=True, is_superuser=True))
    return client


def test_crm_admin_role_without_superuser_cannot_open_django_admin(client, make_user):  # CA-002
    client.force_login(make_user("boss", Role.ADMIN, is_staff=True))

    response = client.get(reverse("admin:index"))

    assert response.status_code == 302
    assert reverse("admin:login") in response.url


def test_superuser_can_open_django_admin(superuser_client):
    assert superuser_client.get(reverse("admin:index")).status_code == 200


def test_changelist_includes_archived_rows_and_filters(superuser_client, make_user):  # CA-004
    Note.objects.create(text="kept-note")
    Note.objects.create(text="gone-note").archive(by=make_user())

    everything = superuser_client.get(reverse(NOTE_CHANGELIST)).content
    archived_only = superuser_client.get(reverse(NOTE_CHANGELIST), {"archived": "yes"}).content

    assert b"kept-note" in everything and b"gone-note" in everything
    assert b"gone-note" in archived_only and b"kept-note" not in archived_only


def _run_action(client, action, notes):
    return client.post(
        reverse(NOTE_CHANGELIST),
        {"action": action, helpers.ACTION_CHECKBOX_NAME: [n.pk for n in notes]},
    )


def test_archive_and_restore_actions(superuser_client):
    note = Note.objects.create(text="hello")

    _run_action(superuser_client, "archive_selected", [note])
    assert Note.all_objects.get(pk=note.pk).is_archived

    _run_action(superuser_client, "restore_selected", [note])
    assert not Note.all_objects.get(pk=note.pk).is_archived


def test_bulk_delete_action_is_removed(superuser_client):
    response = superuser_client.get(reverse(NOTE_CHANGELIST))

    choices = response.context["action_form"].fields["action"].choices
    action_names = [name for name, _label in choices]
    assert "delete_selected" not in action_names
    assert {"archive_selected", "restore_selected"} <= set(action_names)


def test_delete_view_archives_instead_of_deleting(superuser_client):
    note = Note.objects.create(text="hello")

    superuser_client.post(reverse("admin:testapp_note_delete", args=[note.pk]), {"post": "yes"})

    assert Note.all_objects.get(pk=note.pk).is_archived


def test_group_admin_delegates_to_services(groups_world):  # noqa: F811
    world = groups_world
    group = make_group(world)
    admin = GroupAdmin(Group, AdminSite())
    request = SimpleNamespace(user=world["manager"])

    group.capacity = 10
    admin.save_model(request, group, form=None, change=True)
    assert Group.objects.get(pk=group.pk).capacity == 10

    assert admin._archive_one(group, world["manager"])
    assert Group.all_objects.get(pk=group.pk).is_archived
    assert admin._restore_one(group, world["manager"])
    assert not Group.all_objects.get(pk=group.pk).is_archived


def test_room_booking_admin_delegates_to_services(groups_world):  # noqa: F811
    world = groups_world
    booking = RoomBooking.objects.create(
        room=world["room"],
        date=datetime.date(2026, 12, 20),
        start_time=datetime.time(14, 0),
        end_time=datetime.time(15, 0),
        reason="Собрание",
    )
    admin = RoomBookingAdmin(RoomBooking, AdminSite())
    request = SimpleNamespace(user=world["manager"])

    booking.reason = "Родительское собрание"
    admin.save_model(request, booking, form=None, change=True)
    assert RoomBooking.objects.get(pk=booking.pk).reason == "Родительское собрание"

    assert admin._archive_one(booking, world["manager"])
    assert RoomBooking.all_objects.get(pk=booking.pk).is_archived
    assert admin._restore_one(booking, world["manager"])
    assert not RoomBooking.all_objects.get(pk=booking.pk).is_archived
