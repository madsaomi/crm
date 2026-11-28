from datetime import UTC, datetime

import pytest
from django.test import RequestFactory
from simple_history.models import HistoricalRecords

from apps.accounts.roles import Role
from apps.core.models import ArchiveInsteadOfDeleteError
from tests.testapp.models import Note

pytestmark = pytest.mark.django_db


def test_archive_hides_row_from_default_manager(make_user):
    manager = make_user("aysulu", Role.MANAGER)
    note = Note.objects.create(text="hello")

    assert note.archive(by=manager) is True

    assert not Note.objects.filter(pk=note.pk).exists()
    archived = Note.all_objects.get(pk=note.pk)
    assert archived.is_archived
    assert archived.archived_by == manager


def test_all_objects_archived_and_not_archived(make_user):  # API-001
    kept = Note.objects.create(text="kept")
    gone = Note.objects.create(text="gone")
    gone.archive(by=make_user())

    assert list(Note.all_objects.archived()) == [gone]
    assert list(Note.all_objects.not_archived()) == [kept]
    assert not hasattr(Note.objects, "archived")


def test_restore_brings_row_back(make_user):
    note = Note.objects.create(text="hello")
    note.archive(by=make_user("aysulu", Role.MANAGER))

    assert note.restore(by=make_user("boss", Role.ADMIN)) is True

    restored = Note.objects.get(pk=note.pk)
    assert not restored.is_archived
    assert restored.archived_by is None


def test_archive_and_restore_report_no_change(make_user):  # API-007
    first, second = make_user("first"), make_user("second")
    note = Note.objects.create(text="hello")

    assert note.restore(by=first) is False
    note.archive(by=first)
    assert note.archive(by=second) is False

    assert Note.all_objects.get(pk=note.pk).archived_by == first
    assert note.history.count() == 2  # created + one archive


def test_restore_refused_when_constraint_would_break(make_user):  # OO-009
    from django.core.exceptions import ValidationError

    from apps.catalog.models import Branch

    user = make_user()
    old = Branch.objects.create(name="A")
    old.archive(by=user)
    Branch.objects.create(name="A")

    with pytest.raises(ValidationError):
        old.restore(by=user)

    assert old.is_archived and old.archived_by == user  # in-memory state reverted
    assert Branch.all_objects.get(pk=old.pk).is_archived
    assert old.history.count() == 2  # created + archived, no restore row


def test_archive_updates_updated_at(make_user):  # OO-003
    long_ago = datetime(2020, 1, 1, tzinfo=UTC)
    note = Note.objects.create(text="hello")
    Note.all_objects.filter(pk=note.pk).update(updated_at=long_ago)
    note.refresh_from_db()

    note.archive(by=make_user())

    assert Note.all_objects.get(pk=note.pk).updated_at > long_ago


def test_instance_delete_is_refused():  # API-003
    note = Note.objects.create(text="hello")

    with pytest.raises(ArchiveInsteadOfDeleteError, match="archive"):
        note.delete()
    assert Note.objects.filter(pk=note.pk).exists()


@pytest.mark.parametrize("manager", ["objects", "all_objects"])
def test_queryset_delete_is_refused(manager):  # API-003
    Note.objects.create(text="hello")

    with pytest.raises(ArchiveInsteadOfDeleteError):
        getattr(Note, manager).all().delete()
    assert Note.all_objects.count() == 1


def test_hard_delete_removes_rows():  # API-003
    note = Note.objects.create(text="one")
    Note.objects.create(text="two")

    note.hard_delete()
    Note.all_objects.all().hard_delete()

    assert Note.all_objects.count() == 0


def test_history_records_acting_user_for_archive_and_restore(make_user):
    manager = make_user("aysulu", Role.MANAGER)
    admin = make_user("boss", Role.ADMIN)
    note = Note.objects.create(text="hello")

    note.archive(by=manager)
    note.restore(by=admin)

    latest_first = list(note.history.all())
    assert [h.history_user for h in latest_first[:2]] == [admin, manager]
    assert latest_first[1].archived_at is not None
    assert latest_first[0].archived_at is None


def test_save_as_records_user_and_reason(make_user):  # API-006
    manager = make_user("aysulu", Role.MANAGER)
    note = Note.objects.create(text="hello")
    note.text = "changed"

    note.save_as(manager, reason="typo fix")

    latest = note.history.first()
    assert latest.history_user == manager
    assert latest.history_change_reason == "typo fix"


def test_archive_actor_does_not_leak_into_later_saves(make_user):  # CA-001
    manager = make_user("aysulu", Role.MANAGER)
    other = make_user("other", Role.MANAGER)
    note = Note.objects.create(text="hello")
    note.archive(by=manager)

    note.text = "plain save, no request"
    note.save()
    assert note.history.first().history_user is None

    request = RequestFactory().post("/")
    request.user = other
    HistoricalRecords.context.request = request
    try:
        note.text = "saved during a request"
        note.save()
    finally:
        del HistoricalRecords.context.request
    assert note.history.first().history_user == other
