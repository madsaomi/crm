"""The model-agnostic history helper (apps.ui.history) and its component."""

import pytest
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import translation
from django.utils.text import capfirst

from apps.accounts.roles import Role
from apps.core.versions import record_version
from apps.students.models import Contact, ContactKind, Family, Student
from apps.ui.history import Action, history_entries
from tests.testapp.models import Note

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def english():
    """Labels are asserted in the source language, whatever the compiled catalog says."""
    with translation.override("en"):
        yield


def test_creation_lists_initial_values_and_actor(make_user):
    manager = make_user("mgr", Role.MANAGER, first_name="Айсулу")
    note = Note(text="first")
    note.save_as(manager)

    [entry] = history_entries(note)

    assert entry.action is Action.CREATED
    assert entry.actor == manager
    assert [(c.label, c.new) for c in entry.changes] == [("Text", "first")]


def test_change_shows_old_and_new(make_user):
    user = make_user("mgr", Role.MANAGER)
    note = Note(text="first")
    note.save_as(user)
    note.text = "second"
    note.save_as(user)

    latest = history_entries(note)[0]

    assert latest.action is Action.CHANGED
    assert [(c.old, c.new) for c in latest.changes] == [("first", "second")]


def test_archive_and_restore_are_their_own_actions(make_user):
    user = make_user("boss", Role.ADMIN)
    note = Note.objects.create(text="x")
    note.archive(by=user)
    note.restore(by=user)

    actions = [entry.action for entry in history_entries(note)]

    assert actions == [Action.RESTORED, Action.ARCHIVED, Action.CREATED]


def test_bookkeeping_only_saves_are_skipped():
    note = Note.objects.create(text="x")
    note.save()  # only updated_at changes

    assert len(history_entries(note)) == 1


def test_choices_foreign_keys_and_booleans_are_readable(make_user):
    user = make_user("mgr", Role.MANAGER)
    family = Family.objects.create(name="Ивановы")
    student = Student(last_name="Иванов", first_name="Иван")
    student.save_as(user)
    student.family = family
    student.studied_before = True
    student.occupation_type = "university"
    student.save_as(user)

    changes = {c.label: (c.old, c.new) for c in history_entries(student)[0].changes}

    assert changes["Family"] == ("—", "Ивановы")
    assert changes["Occupation"] == ("School pupil", "University student")
    assert changes["Studied at the centre before"] == ("No", "Yes")


def test_entries_of_several_records_are_merged_newest_first(make_user):
    user = make_user("mgr", Role.MANAGER)
    student = Student(last_name="Иванов", first_name="Иван")
    student.save_as(user)
    contact = Contact(student=student, kind=ContactKind.MOTHER, phone="934856080")
    contact.save_as(user)

    entries = history_entries(student, contact)

    assert [e.subject.split(" · ")[0] for e in entries] == ["Contact", "Student"]
    # The contact's parent link is hidden (history_hidden_fields).
    assert "Student" not in [c.label for c in entries[0].changes]


def test_component_renders_who_and_what(make_user):
    user = make_user("mgr", Role.MANAGER, first_name="Айсулу", last_name="Каримова")
    note = Note(text="first")
    note.save_as(user)
    note.text = "second"
    note.save_as(user)

    html = render_to_string("components/history.html", {"entries": history_entries(note)})

    assert "Айсулу Каримова" in html
    assert "first → second" in html


def test_student_card_history_names_the_editor(client, make_user):
    manager = make_user("mgr", Role.MANAGER, first_name="Айсулу", last_name="Каримова")
    client.force_login(manager)
    student = Student.objects.create(last_name="Иванов", first_name="Иван", institution="37 шк")
    data = {
        "last_name": "Иванов",
        "first_name": "Иван",
        "occupation_type": "school",
        "institution": "КГУ",
        "contacts-TOTAL_FORMS": "0",
        "contacts-INITIAL_FORMS": "0",
        "contacts-MIN_NUM_FORMS": "0",
        "contacts-MAX_NUM_FORMS": "1000",
    }
    client.post(
        reverse("students:student_update", args=[student.pk]),
        {**data, "record_version": record_version(student)},
    )

    timeline = reverse("students:student_timeline", args=[student.pk])
    content = client.get(timeline, {"kind": "changes"}).content.decode()

    assert "Айсулу Каримова" in content
    assert "37 шк → КГУ" in content


def test_history_queries_do_not_grow_with_records(make_user, django_assert_max_num_queries):
    """API-025: versions are loaded per model, not per record."""
    from apps.comments.models import Comment

    user = make_user("mgr", Role.MANAGER)
    family = Family.objects.create(name="Ивановы")
    student = Student(last_name="Иванов", first_name="Иван", family=family)
    student.save_as(user)
    contacts = [
        Contact(student=student, kind=ContactKind.MOTHER, phone=f"9348560{i:02d}") for i in range(5)
    ]
    for contact in contacts:
        contact.save_as(user)
    comments = [Comment(target=student, author=user, text=f"c{i}") for i in range(20)]
    for comment in comments:
        comment.save()

    # student + contacts + comments versions, and one family lookup.
    with django_assert_max_num_queries(4):
        entries = history_entries(student, *contacts, *comments)

    assert len(entries) == 1 + 5 + 20


def test_contact_phone_is_formatted_in_history(make_user):
    user = make_user("mgr", Role.MANAGER)
    student = Student.objects.create(last_name="Иванов", first_name="Иван")
    contact = Contact(student=student, kind=ContactKind.MOTHER, phone="934856080")
    contact.save_as(user)
    contact.phone = "901112233"
    contact.save_as(user)

    changes = {c.label: (c.old, c.new) for c in history_entries(contact)[0].changes}

    assert changes["Phone"] == ("93 485 60 80", "90 111 22 33")


def test_child_rows_with_parent_labels_cost_one_query_per_model(
    make_user, django_assert_max_num_queries
):  # API-034
    from apps.catalog.models import Branch, Room

    rooms = []
    for i in range(8):
        branch = Branch.objects.create(name=f"B{i}")
        rooms.append(Room.objects.create(branch=branch, name=f"R{i}", capacity=10))

    # room versions + one in_bulk of branches; Room.__str__ reads the attached branch.
    with django_assert_max_num_queries(2):
        entries = history_entries(*rooms)

    kind = capfirst(Room._meta.verbose_name)
    assert {entry.subject for entry in entries} == {f"{kind} · B{i} · R{i}" for i in range(8)}


def test_history_subject_hook(make_user):  # API-034
    from apps.catalog.models import Branch

    branch = Branch.objects.create(name="Saraev")
    Branch.history_subject = classmethod(lambda cls, version: f"#{version.id}")
    try:
        assert history_entries(branch)[0].subject == f"#{branch.pk}"
    finally:
        del Branch.history_subject
