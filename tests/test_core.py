"""Direct tests of the shared core helpers: calendar bounds and edit versions."""

import datetime

import pytest
from django import forms
from django.core.exceptions import ValidationError
from django.utils import translation

from apps.accounts.roles import Role
from apps.core.months import FIRST_MONTH, LAST_MONTH, shift_month, supported, validate_supported
from apps.core.versions import (
    VERSION_FIELD,
    EditVersion,
    add_version_field,
    record_version,
    version_field,
)
from tests.testapp.models import Note

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def english():
    """Messages are asserted in the source language, whatever the catalog says."""
    with translation.override("en"):
        yield


# --- months ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        (datetime.date(2000, 1, 1), True),
        (datetime.date(2100, 12, 31), True),
        (datetime.date(1999, 12, 31), False),
        (datetime.date(2101, 1, 1), False),
    ],
)
def test_supported_stops_at_the_calendar_bounds(day, expected):
    assert supported(day) is expected


def test_validate_supported_accepts_empty_and_in_range_dates():
    validate_supported(None)
    validate_supported(datetime.date(2026, 9, 1))


def test_validate_supported_explains_the_range():
    with pytest.raises(ValidationError) as caught:
        validate_supported(datetime.date(1999, 12, 31))

    assert caught.value.code == "out_of_range"
    assert "2000" in caught.value.messages[0]
    assert "2100" in caught.value.messages[0]


@pytest.mark.parametrize(
    ("first", "delta", "expected"),
    [
        (datetime.date(2026, 9, 15), 0, datetime.date(2026, 9, 1)),
        (datetime.date(2026, 12, 1), 1, datetime.date(2027, 1, 1)),
        (datetime.date(2026, 1, 1), -1, datetime.date(2025, 12, 1)),
        (datetime.date(2026, 9, 1), 12, datetime.date(2027, 9, 1)),
        (datetime.date(2026, 9, 1), -21, datetime.date(2024, 12, 1)),
    ],
)
def test_shift_month_moves_whole_months(first, delta, expected):
    assert shift_month(first, delta) == expected


def test_shift_month_refuses_to_leave_the_supported_years():
    assert shift_month(FIRST_MONTH, -1) is None
    assert shift_month(LAST_MONTH, 1) is None
    assert shift_month(FIRST_MONTH, 0) == FIRST_MONTH
    assert shift_month(LAST_MONTH, 0) == LAST_MONTH


# --- edit versions --------------------------------------------------------


def test_a_new_record_has_its_own_version():
    assert record_version(None) == "new"

    note = Note.objects.create(text="first")

    assert record_version(note) == f"{note.pk}:{note.updated_at.isoformat()}"


def test_the_version_field_is_hidden_and_optional():
    field = version_field()

    assert isinstance(field, forms.CharField)
    assert isinstance(field.widget, forms.HiddenInput)
    assert field.required is False


def test_add_version_field_carries_the_current_version():
    note = Note.objects.create(text="first")
    form = forms.Form()

    add_version_field(form, note)

    assert VERSION_FIELD in form.fields
    assert form.initial[VERSION_FIELD] == record_version(note)


class VersionedForm(forms.Form):
    record_version = version_field()


def test_edit_version_is_none_without_the_field():
    assert EditVersion.from_form(forms.Form()) is None


def test_edit_version_reads_the_submitted_value():
    form = VersionedForm(data={VERSION_FIELD: "7:2026-12-05T10:00:00+00:00"})
    assert form.is_valid()

    assert EditVersion.from_form(form) == EditVersion("7:2026-12-05T10:00:00+00:00")


def test_a_matching_version_passes():
    note = Note.objects.create(text="first")

    EditVersion(record_version(note)).check(note)


def test_an_empty_version_asks_to_reload():
    note = Note.objects.create(text="first")

    with pytest.raises(ValidationError) as caught:
        EditVersion("").check(note)

    assert caught.value.code == "stale_record"
    assert "Reload the page" in caught.value.messages[0]


def test_a_stale_version_names_the_editor_and_time(make_user):
    first = make_user("mgr", Role.MANAGER, first_name="Dilnoza")
    second = make_user("boss", Role.ADMIN, first_name="Bekzod")
    note = Note(text="first")
    note.save_as(first)
    stale = record_version(note)
    note.text = "second"
    note.save_as(second)
    # The clock can be coarse (Windows, SQLite): force a later version.
    Note.objects.filter(pk=note.pk).update(
        updated_at=note.updated_at + datetime.timedelta(seconds=1)
    )

    with pytest.raises(ValidationError) as caught:
        EditVersion(stale).check(Note.objects.get(pk=note.pk))

    assert caught.value.code == "stale_record"
    assert "Bekzod" in caught.value.messages[0]
    assert "Reload the page" in caught.value.messages[0]


def test_a_missing_row_uses_the_previous_copy_for_the_message(make_user):
    editor = make_user("boss", Role.ADMIN, first_name="Bekzod")
    note = Note(text="first")
    note.save_as(editor)
    stale = record_version(note)
    note.text = "second"
    note.save_as(editor)

    with pytest.raises(ValidationError) as caught:
        EditVersion(stale).check(None, previous=note)

    assert caught.value.code == "stale_record"
    assert "Bekzod" in caught.value.messages[0]


def test_lock_and_check_refuses_a_vanished_record():
    ghost = Note(pk=10_000_000, text="gone")

    with pytest.raises(ValidationError) as caught:
        EditVersion("whatever").lock_and_check(ghost)

    assert caught.value.code == "stale_record"
    assert "no longer exists" in caught.value.messages[0]


def test_lock_and_check_can_allow_a_vanished_record():
    ghost = Note(pk=10_000_000, text="gone")

    assert EditVersion("new").lock_and_check(ghost, allow_missing=True) is None


def test_lock_and_check_returns_the_locked_row():
    note = Note.objects.create(text="first")

    locked = EditVersion(record_version(note)).lock_and_check(note)

    assert locked.pk == note.pk
    assert locked.text == "first"
