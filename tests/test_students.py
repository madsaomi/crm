"""Students, contacts, families: models, access, list search, form with contacts."""

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from apps.accounts.roles import Role
from apps.core.versions import record_version
from apps.students.models import Contact, ContactKind, Family, OccupationType, Student
from apps.students.phones import format_phone, normalize_phone, phone_uri

# --- phone numbers -----------------------------------------------------------


@pytest.mark.parametrize(
    "typed",
    [
        "934856080",
        "93 485 60 80",
        "93-485-60-80",
        "+998 93 485 60 80",
        "998934856080",
        "+998(93)485-60-80",
    ],
)
def test_uzbek_numbers_are_stored_as_nine_digits(typed):
    assert normalize_phone(typed) == "934856080"


def test_other_lengths_keep_all_digits():
    assert normalize_phone("+7 916 123-45-67") == "79161234567"
    assert normalize_phone("71 234 56") == "7123456"


def test_phone_display_and_link():
    assert format_phone("934856080") == "93 485 60 80"
    assert phone_uri("934856080") == "tel:+998934856080"
    assert format_phone("79161234567") == "79161234567"
    assert phone_uri("79161234567") == "tel:+79161234567"


# --- models -----------------------------------------------------------------


def make_student(last_name="Иванов", first_name="Иван", **extra) -> Student:
    return Student.objects.create(last_name=last_name, first_name=first_name, **extra)


def add_contact(student, phone, kind=ContactKind.MOTHER, **extra) -> Contact:
    return Contact.objects.create(student=student, phone=phone, kind=kind, **extra)


@pytest.mark.django_db
def test_contact_save_normalizes_phone():
    contact = add_contact(make_student(), "+998 93 485-60-80")

    contact.refresh_from_db()
    assert contact.phone == "934856080"
    assert contact.phone_display == "93 485 60 80"


@pytest.mark.django_db
def test_invalid_phone_is_rejected():
    contact = Contact(student=make_student(), phone="12", kind=ContactKind.OWN)

    with pytest.raises(ValidationError) as error:
        contact.full_clean()
    assert "phone" in error.value.message_dict


@pytest.mark.django_db
def test_kind_label_required_for_other():
    contact = Contact(student=make_student(), phone="934856080", kind=ContactKind.OTHER)

    with pytest.raises(ValidationError) as error:
        contact.full_clean()
    assert "kind_label" in error.value.message_dict

    contact.kind_label = "бабушка"
    contact.full_clean()
    assert contact.who == "бабушка"


@pytest.mark.django_db
def test_kind_label_is_dropped_for_named_kinds():
    contact = Contact(
        student=make_student(), phone="934856080", kind=ContactKind.MOTHER, kind_label="x"
    )
    contact.full_clean()

    assert contact.kind_label == ""


@pytest.mark.django_db
def test_siblings_share_a_mothers_number():
    family = Family.objects.create(name="Ивановы")
    ivan = make_student(family=family)
    petr = make_student(first_name="Пётр", family=family)
    make_student(first_name="Чужой")
    add_contact(ivan, "934856080")
    add_contact(petr, "934856080")  # no unique constraint on phone

    assert list(ivan.siblings()) == [petr]
    assert list(make_student(first_name="Один").siblings()) == []


@pytest.mark.django_db
def test_archived_sibling_is_not_listed(make_user):
    family = Family.objects.create(name="Ивановы")
    ivan = make_student(family=family)
    petr = make_student(first_name="Пётр", family=family)
    petr.archive(by=make_user("mgr", Role.MANAGER))

    assert list(ivan.siblings()) == []


@pytest.mark.django_db
def test_unnamed_family_has_a_readable_label():
    family = Family.objects.create()

    assert str(family.pk) in str(family)


@pytest.mark.django_db
def test_study_summary():
    pupil = make_student(grade=8, institution="37 шк")
    worker = make_student(occupation_type=OccupationType.WORK)

    assert pupil.study_summary.startswith("37 шк, ")
    assert "8" in pupil.study_summary
    assert worker.study_summary == worker.get_occupation_type_display()


# --- access -----------------------------------------------------------------


@pytest.fixture
def student():
    s = make_student(grade=8, institution="37 шк")
    add_contact(s, "934856080")
    return s


@pytest.fixture
def login(client, make_user):
    def _login(role: Role):
        client.force_login(make_user(f"user-{role}", role))
        return client

    return _login


def student_urls(student):
    return {
        "list": reverse("students:student_list"),
        "card": reverse("students:student_detail", args=[student.pk]),
        "create": reverse("students:student_create"),
        "update": reverse("students:student_update", args=[student.pk]),
    }


@pytest.mark.django_db
@pytest.mark.parametrize("screen", ["create", "update"])
def test_teacher_cannot_add_or_edit_students(login, student, screen):
    client = login(Role.TEACHER)

    assert client.get(student_urls(student)[screen]).status_code == 403


@pytest.mark.django_db
def test_teacher_without_groups_sees_no_students(login, student):
    client = login(Role.TEACHER)

    assert client.get(student_urls(student)["card"]).status_code == 404
    assert student.full_name not in client.get(student_urls(student)["list"]).content.decode()


@pytest.mark.django_db
def test_teacher_cannot_archive(login, student):
    client = login(Role.TEACHER)

    response = client.post(reverse("students:student_archive", args=[student.pk]))

    assert response.status_code == 403
    student.refresh_from_db()
    assert not student.is_archived


@pytest.mark.django_db
def test_supporter_reads_but_cannot_write(login, student):
    client = login(Role.SUPPORTER)
    urls = student_urls(student)

    assert client.get(urls["list"]).status_code == 200
    card = client.get(urls["card"])
    assert card.status_code == 200
    assert card.context["edit_url"] is None
    assert card.context["archive_url"] is None
    content = card.content.decode()
    assert urls["update"] not in content
    assert client.get(urls["create"]).status_code == 403
    assert client.get(urls["update"]).status_code == 403
    assert client.post(reverse("students:student_archive", args=[student.pk])).status_code == 403
    listing = client.get(urls["list"]).content.decode()
    assert urls["update"] not in listing
    assert urls["card"] in listing


@pytest.mark.django_db
def test_manager_sees_write_controls(login, student):
    client = login(Role.MANAGER)
    urls = student_urls(student)

    card = client.get(urls["card"])
    assert card.context["edit_url"] == urls["update"]
    assert card.context["archive_url"] == reverse("students:student_archive", args=[student.pk])
    assert client.get(urls["create"]).status_code == 200
    assert client.get(urls["update"]).status_code == 200


@pytest.mark.django_db
def test_archived_student_card_opens_with_restore(login, student, make_user):
    student.archive(by=make_user("boss", Role.ADMIN))
    client = login(Role.ADMIN)

    card = client.get(reverse("students:student_detail", args=[student.pk]))

    assert card.status_code == 200
    assert card.context["edit_url"] is None
    assert card.context["restore_url"] == reverse("students:student_restore", args=[student.pk])


@pytest.mark.django_db
def test_manager_cannot_restore_a_student(login, student, make_user):  # API-031
    student.archive(by=make_user("boss", Role.ADMIN))
    client = login(Role.MANAGER)
    restore_url = reverse("students:student_restore", args=[student.pk])

    card = client.get(student.get_absolute_url())
    assert card.status_code == 200
    assert card.context["restore_url"] is None
    listing = client.get(reverse("students:student_list"), {"archived": "1"}).content.decode()
    assert restore_url not in listing
    assert client.post(restore_url).status_code == 403
    student.refresh_from_db()
    assert student.is_archived


# --- list and search --------------------------------------------------------


def listed(client, **params) -> list[Student]:
    response = client.get(reverse("students:student_list"), params)
    assert response.status_code == 200
    return [row["object"] for row in response.context["rows"]]


@pytest.mark.django_db
def test_search_by_name_words(login):
    ivan = make_student("Иванов", "Иван")
    make_student("Петров", "Пётр")
    client = login(Role.MANAGER)

    # Case kept as stored: SQLite's LIKE folds only ASCII case.
    assert listed(client, q="Иванов Иван") == [ivan]
    assert listed(client, q="Иван") == [ivan]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "typed",
    ["934856080", "93 485 60 80", "+998 93 485-60-80", "998934856080", "485 60", "+998 93 485"],
)
def test_search_by_phone_in_any_format(login, typed):
    ivan = make_student()
    add_contact(ivan, "934856080")
    add_contact(ivan, "934856080", kind=ContactKind.FATHER)  # two matching contacts
    other = make_student("Петров", "Пётр")
    add_contact(other, "901112233")
    client = login(Role.MANAGER)

    assert listed(client, q=typed) == [ivan]


@pytest.mark.django_db
def test_archived_contact_does_not_match(login, make_user):
    ivan = make_student()
    contact = add_contact(ivan, "934856080")
    contact.archive(by=make_user("boss", Role.ADMIN))
    client = login(Role.MANAGER)

    assert listed(client, q="934856080") == []


@pytest.mark.django_db
@pytest.mark.parametrize("typed", ["934856080", "+998 93 485"])
def test_archived_contact_does_not_match_through_another_contact(login, make_user, typed):
    """The phone and "not archived" conditions apply to the same contact row."""
    ivan = make_student()
    add_contact(ivan, "934856080").archive(by=make_user("boss", Role.ADMIN))
    add_contact(ivan, "901112233", kind=ContactKind.FATHER)
    client = login(Role.MANAGER)

    assert listed(client, q=typed) == []


@pytest.mark.django_db
def test_phone_search_paginates_without_duplicates(login):
    """30 siblings share both parents' numbers: every student once, counts right."""
    for index in range(30):
        s = make_student("Иванов", f"Ребёнок {index:02d}")
        add_contact(s, "934856080")
        add_contact(s, "+998 93 485 60 80", kind=ContactKind.FATHER)
    client = login(Role.MANAGER)

    first = client.get(reverse("students:student_list"), {"q": "93 485 60 80"})
    second = client.get(reverse("students:student_list"), {"q": "93 485 60 80", "page": 2})

    assert first.context["paginator"].count == 30
    ids = [row["object"].pk for row in first.context["rows"]] + [
        row["object"].pk for row in second.context["rows"]
    ]
    assert len(ids) == 30
    assert len(set(ids)) == 30


@pytest.mark.django_db
def test_list_filters(login):
    pupil = make_student(grade=8, studied_before=True)
    make_student("Петров", "Пётр", occupation_type=OccupationType.WORK)
    client = login(Role.MANAGER)

    assert listed(client, grade="8") == [pupil]
    assert listed(client, studied_before="1") == [pupil]
    assert pupil not in listed(client, occupation="work")


@pytest.mark.django_db
def test_list_shows_contacts_and_links_name_to_card(login, student):
    client = login(Role.SUPPORTER)

    content = client.get(reverse("students:student_list")).content.decode()

    assert "93 485 60 80" in content
    assert f'href="{student.get_absolute_url()}"' in content


@pytest.mark.django_db
def test_list_hides_archived_contacts(login, student, make_user):
    student.contacts.get().archive(by=make_user("boss", Role.ADMIN))
    client = login(Role.MANAGER)

    content = client.get(reverse("students:student_list")).content.decode()

    assert "93 485 60 80" not in content


# --- form with contacts -----------------------------------------------------


def management(prefix="contacts", total=1, initial=0) -> dict[str, str]:
    return {
        f"{prefix}-TOTAL_FORMS": str(total),
        f"{prefix}-INITIAL_FORMS": str(initial),
        f"{prefix}-MIN_NUM_FORMS": "0",
        f"{prefix}-MAX_NUM_FORMS": "1000",
    }


STUDENT_FIELDS = {
    "last_name": "Иванов",
    "first_name": "Иван",
    "occupation_type": "school",
    "institution": "37 шк",
    "grade": "8",
}


@pytest.mark.django_db
def test_create_student_with_contacts(login):
    client = login(Role.MANAGER)
    data = {
        **STUDENT_FIELDS,
        **management(total=2),
        "contacts-0-kind": "mother",
        "contacts-0-phone": "+998 93 485 60 80",
        "contacts-1-kind": "other",
        "contacts-1-kind_label": "бабушка",
        "contacts-1-phone": "90 111 22 33",
    }

    response = client.post(reverse("students:student_create"), data)

    student = Student.objects.get()
    assert response.status_code == 302
    assert response.url == student.get_absolute_url()
    assert [(c.kind, c.kind_label, c.phone) for c in student.contacts.all()] == [
        ("mother", "", "934856080"),
        ("other", "бабушка", "901112233"),
    ]


@pytest.mark.django_db
def test_invalid_contact_keeps_student_unsaved(login):
    client = login(Role.MANAGER)
    data = {
        **STUDENT_FIELDS,
        **management(total=1),
        "contacts-0-kind": "other",
        "contacts-0-phone": "934856080",
    }

    response = client.post(reverse("students:student_create"), data)

    assert response.status_code == 200
    assert not Student.objects.exists()
    assert response.context["formset"].errors[0]["kind_label"]


@pytest.mark.django_db
def test_empty_extra_contact_row_is_ignored(login):
    client = login(Role.MANAGER)
    data = {**STUDENT_FIELDS, **management(total=1), "contacts-0-kind": "own"}

    client.post(reverse("students:student_create"), data)

    assert Student.objects.get().contacts.count() == 0


@pytest.mark.django_db
def test_edit_removing_a_contact_archives_it_and_records_the_actor(client, make_user):
    manager = make_user("mgr", Role.MANAGER)
    client.force_login(manager)
    student = make_student()
    keep = add_contact(student, "934856080")
    remove = add_contact(student, "901112233", kind=ContactKind.FATHER)
    data = {
        **STUDENT_FIELDS,
        **management(total=3, initial=2),
        "record_version": record_version(student),
        "contacts-0-record_version": record_version(keep),
        "contacts-1-record_version": record_version(remove),
        "contacts-0-id": str(keep.pk),
        "contacts-0-kind": "mother",
        "contacts-0-phone": "93 485 60 80",
        "contacts-1-id": str(remove.pk),
        "contacts-1-kind": "father",
        "contacts-1-phone": "90 111 22 33",
        "contacts-1-DELETE": "on",
        "contacts-2-kind": "own",
        "contacts-2-phone": "",
    }

    response = client.post(reverse("students:student_update", args=[student.pk]), data)

    assert response.status_code == 302
    assert list(student.contacts.all()) == [keep]
    remove = Contact.all_objects.get(pk=remove.pk)
    assert remove.is_archived
    assert remove.archived_by == manager
    assert remove.history.first().history_user == manager
    student.refresh_from_db()
    assert student.history.first().history_user == manager
    assert student.institution == "37 шк"


@pytest.mark.django_db
def test_new_family_is_created_from_the_form(login):
    client = login(Role.MANAGER)
    data = {**STUDENT_FIELDS, **management(total=0), "new_family_name": "Ивановы"}

    client.post(reverse("students:student_create"), data)

    assert Student.objects.get().family.name == "Ивановы"


@pytest.mark.django_db
def test_family_and_new_family_are_exclusive(login):
    family = Family.objects.create(name="Петровы")
    client = login(Role.MANAGER)
    data = {
        **STUDENT_FIELDS,
        **management(total=0),
        "family": str(family.pk),
        "new_family_name": "Ивановы",
    }

    response = client.post(reverse("students:student_create"), data)

    assert response.status_code == 200
    assert "new_family_name" in response.context["form"].errors
    assert not Student.objects.exists()


@pytest.mark.django_db
def test_archived_family_stays_selectable_for_its_students(login, make_user):
    family = Family.objects.create(name="Ивановы")
    student = make_student(family=family)
    family.archive(by=make_user("boss", Role.ADMIN))
    client = login(Role.MANAGER)

    form = client.get(reverse("students:student_update", args=[student.pk])).context["form"]

    assert family in form.fields["family"].queryset
    new_form = client.get(reverse("students:student_create")).context["form"]
    assert family not in new_form.fields["family"].queryset


@pytest.mark.django_db
def test_card_shows_contacts_siblings_and_history(login, make_user):
    family = Family.objects.create(name="Ивановы")
    ivan = make_student(family=family)
    petr = make_student(first_name="Пётр", family=family)
    add_contact(ivan, "934856080")
    client = login(Role.SUPPORTER)

    response = client.get(ivan.get_absolute_url())
    content = response.content.decode()

    assert 'href="tel:+998934856080"' in content
    assert "93 485 60 80" in content
    assert f'href="{petr.get_absolute_url()}"' in content
    assert response.context["history"]  # creation of the student and its contact


@pytest.mark.django_db
def test_archive_and_restore_from_the_card_come_back_to_it(login, student):  # API-029
    client = login(Role.MANAGER)
    card = student.get_absolute_url()

    response = client.post(reverse("students:student_archive", args=[student.pk]), {"next": card})
    assert response.status_code == 302
    assert response.url == card
    client = login(Role.ADMIN)  # only administrators restore (API-031)
    archived_card = client.get(card)
    assert archived_card.context["restore_url"]
    assert 'class="badge"' in archived_card.content.decode()

    response = client.post(reverse("students:student_restore", args=[student.pk]), {"next": card})
    assert response.url == card
    student.refresh_from_db()
    assert not student.is_archived


@pytest.mark.django_db
def test_archive_ignores_an_outside_next(login, student):  # API-029
    client = login(Role.MANAGER)

    response = client.post(
        reverse("students:student_archive", args=[student.pk]), {"next": "https://evil.example/"}
    )

    assert response.url == reverse("students:student_list")


@pytest.mark.django_db
def test_card_buttons_post_next(login, student):  # API-029
    content = login(Role.MANAGER).get(student.get_absolute_url()).content.decode()

    assert f'name="next" value="{student.get_absolute_url()}"' in content


@pytest.mark.django_db
def test_list_rows_have_no_separate_open_button(login, student):
    response = login(Role.MANAGER).get(reverse("students:student_list"))

    [row] = response.context["rows"]
    assert [action.url_name for action, _ in row["actions"]] == [
        "students:student_update",
        "students:student_archive",
    ]


@pytest.mark.django_db
def test_new_family_is_not_created_without_commit():  # OO-019
    from apps.students.forms import StudentForm

    form = StudentForm(data={**STUDENT_FIELDS, "new_family_name": "Ивановы"})
    assert form.is_valid(), form.errors

    form.save(commit=False)

    assert not Family.objects.exists()


@pytest.mark.django_db
def test_list_rows_use_popup_menu_for_actions(login, student):
    content = login(Role.MANAGER).get(reverse("students:student_list")).content.decode()

    assert 'x-data="popupMenu()"' in content
    assert 'role="menu"' in content
    assert 'role="menuitem"' in content
    assert "aria-labelledby=" in content
    assert "hx-confirm=" in content
    assert reverse("students:student_update", args=[student.pk]) in content


@pytest.mark.django_db
def test_student_list_shows_row_numbers_groups_and_primary_contact(client, make_user):
    import datetime

    from apps.catalog.models import Branch, Direction, Level, Room
    from apps.groups.models import Enrollment, Group
    from apps.groups.weekdays import MWF

    branch = Branch.objects.create(name="Сараев")
    room = Room.objects.create(branch=branch, name="101", capacity=12)
    direction = Direction.objects.create(name="Kids English")
    level = Level.objects.create(direction=direction, name="Kids 5-6")
    teacher = make_user("aysulu", Role.TEACHER, first_name="Aysulu")
    group = Group.objects.create(
        direction=direction,
        level=level,
        teacher=teacher,
        room=room,
        weekdays=MWF,
        start_time=datetime.time(9, 0),
        duration_minutes=90,
        start_date=datetime.date(2026, 9, 1),
        capacity=12,
        monthly_price=690_000,
    )
    student = make_student()
    add_contact(student, "901112233", kind=ContactKind.FATHER)
    add_contact(student, "934856080", kind=ContactKind.OWN)
    Enrollment.objects.create(
        student=student,
        group=group,
        contract_number="LS5-1",
        start_date=datetime.date(2026, 9, 1),
    )

    client.force_login(make_user("mgr", Role.MANAGER))
    response = client.get(reverse("students:student_list"))
    content = response.content.decode()

    assert response.context["rows"][0]["cells"][0]["value"] == 1
    assert "Kids 5-6 · MWF 09:00" in content
    assert group.get_absolute_url() in content
    assert "93 485 60 80" in content
    assert "90 111 22 33" not in content


@pytest.mark.django_db
def test_student_list_teacher_does_not_see_phones_or_other_groups(client, make_user):
    import datetime

    from apps.catalog.models import Branch, Direction, Level, Room
    from apps.groups.models import Enrollment, Group
    from apps.groups.weekdays import MWF, TTS

    branch = Branch.objects.create(name="Сараев")
    room1 = Room.objects.create(branch=branch, name="101", capacity=12)
    room2 = Room.objects.create(branch=branch, name="102", capacity=12)
    direction = Direction.objects.create(name="Kids English")
    level1 = Level.objects.create(direction=direction, name="Kids 5-6")
    level2 = Level.objects.create(direction=direction, name="Kids 7-8")
    teacher1 = make_user("t1", Role.TEACHER, first_name="Aysulu")
    teacher2 = make_user("t2", Role.TEACHER, first_name="Bekzod")
    group1 = Group.objects.create(
        direction=direction,
        level=level1,
        teacher=teacher1,
        room=room1,
        weekdays=MWF,
        start_time=datetime.time(9, 0),
        duration_minutes=90,
        start_date=datetime.date(2026, 9, 1),
        capacity=12,
        monthly_price=690_000,
    )
    group2 = Group.objects.create(
        direction=direction,
        level=level2,
        teacher=teacher2,
        room=room2,
        weekdays=TTS,
        start_time=datetime.time(14, 0),
        duration_minutes=90,
        start_date=datetime.date(2026, 9, 1),
        capacity=12,
        monthly_price=690_000,
    )
    student = make_student()
    add_contact(student, "934856080", kind=ContactKind.MOTHER)
    Enrollment.objects.create(
        student=student, group=group1, contract_number="C-1", start_date=datetime.date(2026, 9, 1)
    )
    Enrollment.objects.create(
        student=student, group=group2, contract_number="C-2", start_date=datetime.date(2026, 9, 1)
    )

    client.force_login(teacher1)
    content = client.get(reverse("students:student_list")).content.decode()

    assert "93 485 60 80" not in content
    assert "934856080" not in content
    assert "tel:" not in content
    assert "Kids 5-6 · MWF 09:00" in content
    assert "Kids 7-8 · TTS 14:00" not in content


@pytest.mark.django_db
def test_student_list_links_the_primary_contact_to_call(client, make_user):
    """On a phone the number in the list is tap-to-call, as on the card."""
    add_contact(make_student(), "934856080", kind=ContactKind.MOTHER)
    make_student("Петров")  # no contacts: a dash, not an empty link

    client.force_login(make_user("mgr", Role.MANAGER))
    content = client.get(reverse("students:student_list")).content.decode()

    assert '<a href="tel:+998934856080" class="link whitespace-nowrap tabular-nums">' in content
    assert "93 485 60 80</a>" in content
    assert 'href="tel:"' not in content


@pytest.mark.django_db
def test_student_export_keeps_the_primary_contact_as_text(client, make_user):
    from io import BytesIO

    from openpyxl import load_workbook

    add_contact(make_student(), "934856080", kind=ContactKind.MOTHER)
    client.force_login(make_user("boss", Role.ADMIN))

    response = client.get(reverse("students:student_export"))

    assert response.status_code == 200
    book = load_workbook(BytesIO(b"".join(response.streaming_content)), read_only=True)
    cells = [str(value) for row in book.active.values for value in row if value is not None]
    book.close()
    assert any(cell.endswith(": 93 485 60 80") for cell in cells)
    assert not any("tel:" in cell or "<a" in cell for cell in cells)


@pytest.mark.django_db
def test_student_list_queries_stay_constant(client, make_user):
    import datetime

    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from apps.catalog.models import Branch, Direction, Level, Room
    from apps.groups.models import Enrollment, Group
    from apps.groups.weekdays import MWF

    branch = Branch.objects.create(name="Сараев")
    room = Room.objects.create(branch=branch, name="101", capacity=12)
    direction = Direction.objects.create(name="Kids English")
    level = Level.objects.create(direction=direction, name="Kids 5-6")
    teacher = make_user("aysulu", Role.TEACHER, first_name="Aysulu")
    group = Group.objects.create(
        direction=direction,
        level=level,
        teacher=teacher,
        room=room,
        weekdays=MWF,
        start_time=datetime.time(9, 0),
        duration_minutes=90,
        start_date=datetime.date(2026, 9, 1),
        capacity=12,
        monthly_price=690_000,
    )

    def add_student_with_data(idx: int) -> None:
        s = make_student("Иванов", f"Ученик {idx}")
        add_contact(s, f"93485608{idx}", kind=ContactKind.OWN)
        add_contact(s, f"90111223{idx}", kind=ContactKind.FATHER)
        Enrollment.objects.create(
            student=s, group=group, contract_number=f"C-{idx}", start_date=datetime.date(2026, 9, 1)
        )

    add_student_with_data(0)
    client.force_login(make_user("mgr", Role.MANAGER))
    url = reverse("students:student_list")

    with CaptureQueriesContext(connection) as one_student:
        assert client.get(url).status_code == 200

    for idx in range(1, 6):
        add_student_with_data(idx)

    with CaptureQueriesContext(connection) as many_students:
        assert client.get(url).status_code == 200

    assert len(many_students) == len(one_student)


# --- possible duplicate on «New student» ----------------------------------------


def new_student_data(last_name="Каримов", first_name="Азиз", phone="", **extra) -> dict:
    data = {
        "last_name": last_name,
        "first_name": first_name,
        "occupation_type": "school",
        **management(total=1),
        # The default kind with no phone is an untouched extra row, ignored.
        "contacts-0-kind": "own",
        "contacts-0-phone": phone,
    }
    data.update(extra)
    return data


@pytest.mark.django_db
def test_same_name_is_held_once_with_a_link_to_the_existing_card(login, unicode_casefold):
    existing = make_student("Каримов", "Азиз")
    add_contact(existing, "901234567")
    client = login(Role.MANAGER)

    response = client.post(reverse("students:student_create"), new_student_data("каримов", "азиз"))

    assert response.status_code == 200
    assert Student.objects.count() == 1
    content = response.content.decode()
    assert "Возможно, этот ученик уже есть в CRM" in content
    assert f'href="{existing.get_absolute_url()}"' in content
    assert 'name="confirm_new"' in content


@pytest.mark.django_db
def test_ticking_confirm_saves_the_same_name_anyway(login):
    make_student("Каримов", "Азиз")
    client = login(Role.MANAGER)

    response = client.post(
        reverse("students:student_create"),
        new_student_data("Каримов", "Азиз", confirm_new="1"),
    )

    assert response.status_code == 302
    assert Student.objects.filter(last_name="Каримов", first_name="Азиз").count() == 2


@pytest.mark.django_db
def test_archived_namesake_is_listed_with_the_archive_badge(login, make_user):
    existing = make_student("Каримов", "Азиз")
    existing.archive(by=make_user("boss", Role.ADMIN))
    client = login(Role.MANAGER)

    response = client.post(reverse("students:student_create"), new_student_data())

    assert response.status_code == 200
    assert Student.all_objects.count() == 1
    content = response.content.decode()
    assert f'href="{existing.get_absolute_url()}"' in content
    assert '<span class="badge">В архиве</span>' in content


@pytest.mark.django_db
def test_namesake_told_apart_by_birth_date_or_phones_is_not_held(login):
    import datetime

    other = make_student("Каримов", "Азиз", birth_date=datetime.date(2010, 5, 1))
    add_contact(other, "901234567")
    client = login(Role.MANAGER)

    by_birth = client.post(
        reverse("students:student_create"),
        new_student_data(birth_date="2012-03-04", phone="90 555 11 22"),
    )
    by_phones = client.post(
        reverse("students:student_create"),
        new_student_data(phone="93 485 60 80"),
    )

    assert by_birth.status_code == 302
    assert by_phones.status_code == 302
    assert Student.objects.count() == 3


@pytest.mark.django_db
def test_shared_phone_with_another_name_is_not_held(login):
    # Brothers and sisters share their parents' phones.
    brother = make_student("Каримов", "Азиз")
    add_contact(brother, "901234567")
    client = login(Role.MANAGER)

    response = client.post(
        reverse("students:student_create"),
        new_student_data("Каримова", "Малика", phone="90 123 45 67"),
    )

    assert response.status_code == 302
    assert Student.objects.count() == 2


@pytest.mark.django_db
def test_editing_is_not_checked_for_namesakes(login):
    make_student("Каримов", "Азиз")
    student = make_student("Каримов", "Бобур")
    client = login(Role.MANAGER)
    data = new_student_data("Каримов", "Азиз", record_version=record_version(student))

    response = client.post(reverse("students:student_update", args=[student.pk]), data)

    assert response.status_code == 302
    student.refresh_from_db()
    assert student.first_name == "Азиз"


# --- «Add a brother or sister» from the card ------------------------------------


@pytest.mark.django_db
def test_manager_card_links_to_a_new_sibling_in_the_family(login):
    family = Family.objects.create(name="Каримовы")
    student = make_student("Каримов", "Азиз", family=family)
    client = login(Role.MANAGER)

    content = client.get(student.get_absolute_url()).content.decode()

    create = reverse("students:student_create")
    assert f'href="{create}?family={family.pk}&amp;next=' in content
    assert "Добавить брата или сестру" in content


@pytest.mark.django_db
def test_supporter_card_has_no_add_sibling_link(login):
    family = Family.objects.create(name="Каримовы")
    student = make_student("Каримов", "Азиз", family=family)
    client = login(Role.SUPPORTER)

    content = client.get(student.get_absolute_url()).content.decode()

    assert f"?family={family.pk}" not in content
    assert "Добавить брата или сестру" not in content


@pytest.mark.django_db
def test_new_student_form_starts_in_the_given_family(login):
    family = Family.objects.create(name="Каримовы")
    sibling = make_student("Каримов", "Азиз", family=family)
    client = login(Role.MANAGER)

    response = client.get(
        reverse("students:student_create"),
        {"family": family.pk, "next": sibling.get_absolute_url()},
    )

    assert response.status_code == 200
    assert response.context["form"].initial["family"] == family.pk
    assert response.context["form"].initial["last_name"] == "Каримов"
    assert response.context["cancel_url"] == sibling.get_absolute_url()


@pytest.mark.django_db
@pytest.mark.parametrize("value", ["999999", "abc", "-1"])
def test_unknown_family_gives_an_empty_form(login, value):
    client = login(Role.MANAGER)

    response = client.get(reverse("students:student_create"), {"family": value})

    assert response.status_code == 200
    assert "family" not in response.context["form"].initial
    assert "last_name" not in response.context["form"].initial


@pytest.mark.django_db
def test_outside_next_is_ignored_for_cancel(login):
    client = login(Role.MANAGER)

    response = client.get(reverse("students:student_create"), {"next": "https://evil.example/"})

    assert response.context["cancel_url"] == reverse("students:student_list")


@pytest.mark.django_db
def test_sibling_added_from_the_card_joins_the_family(login):
    family = Family.objects.create(name="Каримовы")
    aziz = make_student("Каримов", "Азиз", family=family)
    client = login(Role.MANAGER)

    response = client.post(
        f"{reverse('students:student_create')}?family={family.pk}",
        new_student_data("Каримова", "Малика", family=str(family.pk)),
    )

    assert response.status_code == 302
    malika = Student.objects.get(first_name="Малика")
    assert malika.family == family
    assert list(aziz.siblings()) == [malika]
    assert list(malika.siblings()) == [aziz]
