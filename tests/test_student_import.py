"""Students imported from an Excel sheet (task 31)."""

import datetime
import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from openpyxl import Workbook

from apps.accounts.roles import Role
from apps.students import importing
from apps.students.models import Contact, ContactKind, Student, StudentImport

pytestmark = pytest.mark.django_db

HEADER = ["ФИО", "Дата рождения", "Школа", "Класс", "Телефон мамы", "Телефон", "Примечание"]


def xlsx(rows, header=HEADER, name="ученики.xlsx"):
    book = Workbook()
    sheet = book.active
    sheet.append(header)
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return SimpleUploadedFile(name, buffer.getvalue())


@pytest.fixture
def admin_client(client, make_user):
    client.force_login(make_user("admin", Role.ADMIN))
    return client


def upload(client, rows, **kwargs):
    response = client.post(reverse("students:student_import"), {"file": xlsx(rows, **kwargs)})
    assert response.status_code == 302, response.content.decode()[:2000]
    return StudentImport.objects.latest("pk")


# --- parsing -----------------------------------------------------------------


def test_headers_are_guessed_in_russian():
    assert importing.guess_mapping(HEADER) == [
        "full_name",
        "birth_date",
        "institution",
        "grade",
        "phone_mother",
        "phone_own",
        "note",
    ]


def test_separate_name_columns_and_unknown_columns():
    mapping = importing.guess_mapping(["Фамилия", "Имя", "Отчество", "Цвет глаз"])
    assert mapping == ["last_name", "first_name", "middle_name", ""]


def test_a_field_is_used_once():
    assert importing.guess_mapping(["Телефон", "Телефон 2"]) == ["phone_own", ""]


def test_full_name_split_and_values_cleaned():
    mapping = importing.guess_mapping(HEADER)
    [row] = importing.plan_rows(
        [
            [
                "Каримов Алишер Рустамович",
                "2012-03-05",
                "37 школа",
                "8 А",
                "+998 93 485-60-80",
                "",
                "",
            ]
        ],
        mapping,
    )
    assert row.status == importing.NEW
    assert row.student["last_name"] == "Каримов"
    assert row.student["first_name"] == "Алишер"
    assert row.student["middle_name"] == "Рустамович"
    assert row.student["birth_date"] == datetime.date(2012, 3, 5)
    assert row.student["grade"] == 8
    assert row.contacts == [(ContactKind.MOTHER, "934856080")]
    assert not row.warnings


def test_unreadable_values_go_to_the_note_with_a_warning():
    mapping = importing.guess_mapping(HEADER)
    [row] = importing.plan_rows(
        [["Каримов Алишер", "весной", "", "выпускник", "123", "", "любит шахматы"]], mapping
    )
    assert row.status == importing.NEW
    assert "grade" not in row.student and "birth_date" not in row.student
    assert len(row.warnings) == 3
    note = row.student["note"]
    assert "любит шахматы" in note and "весной" in note and "выпускник" in note and "123" in note


def test_row_without_first_name_is_an_error():
    [row] = importing.plan_rows(
        [["Каримов", "", "", "", "", "", ""]], importing.guess_mapping(HEADER)
    )
    assert row.status == importing.ERROR


def test_duplicates_in_the_crm_and_in_the_file():
    existing = Student.objects.create(last_name="Каримов", first_name="Алишер")
    Contact.objects.create(student=existing, phone="934856080")
    mapping = importing.guess_mapping(HEADER)
    rows = importing.plan_rows(
        [
            ["каримов алишер", "", "", "", "93 485 60 80", "", ""],  # same phone → CRM duplicate
            ["Каримов Алишер", "", "", "", "90 111 22 33", "", ""],  # other phone → new
            ["Иванов Тимур", "", "", "", "", "", ""],
            ["Иванов Тимур", "", "", "", "", "", ""],  # repeated in the file
        ],
        mapping,
    )
    assert [row.status for row in rows] == [
        importing.DUPLICATE,
        importing.NEW,
        importing.NEW,
        importing.DUPLICATE,
    ]
    assert rows[0].duplicate_of == existing


def test_different_birth_dates_are_different_students():
    Student.objects.create(
        last_name="Иванов", first_name="Тимур", birth_date=datetime.date(2010, 1, 1)
    )
    [row] = importing.plan_rows(
        [["Иванов Тимур", "02.02.2012", "", "", "", "", ""]], importing.guess_mapping(HEADER)
    )
    assert row.status == importing.NEW


def test_not_an_excel_file():
    with pytest.raises(importing.ImportFileError):
        importing.read_workbook(io.BytesIO(b"not a zip"))


def test_row_limit():
    rows = [[f"Ученик{index} Имя"] for index in range(importing.MAX_ROWS + 1)]
    with pytest.raises(importing.ImportFileError):
        importing.read_workbook(xlsx(rows, header=["ФИО"]))


# --- screens -----------------------------------------------------------------


@pytest.mark.parametrize("role", [Role.MANAGER, Role.SUPPORTER, Role.TEACHER])
def test_only_admins_import(client, make_user, role):
    client.force_login(make_user("someone", role))
    assert client.get(reverse("students:student_import")).status_code == 403


def test_list_shows_the_import_button_to_admins_only(client, make_user):
    client.force_login(make_user("mgr", Role.MANAGER))
    assert "Импорт из Excel" not in client.get(reverse("students:student_list")).content.decode()
    client.force_login(make_user("adm", Role.ADMIN))
    assert "Импорт из Excel" in client.get(reverse("students:student_list")).content.decode()


def test_upload_preview_and_import(admin_client):
    batch = upload(
        admin_client,
        [
            ["Каримов Алишер", "05.03.2012", "37 школа", "8", "93 485 60 80", "90 111 22 33", ""],
            ["Без Имени"[:3], "", "", "", "", "", ""],
        ],
    )
    page = admin_client.get(batch.get_absolute_url()).content.decode()
    assert "Импортировать 1 ученика" in page
    assert "93 485 60 80" in page
    assert Student.objects.count() == 0  # nothing saved before the import

    response = admin_client.post(batch.get_absolute_url(), {"action": "import"})
    assert response.status_code == 302
    student = Student.objects.get()
    assert student.full_name == "Каримов Алишер"
    assert {(c.kind, c.phone) for c in student.contacts.all()} == {
        (ContactKind.MOTHER, "934856080"),
        (ContactKind.OWN, "901112233"),
    }
    assert student.history.get().history_user.username == "admin"
    batch.refresh_from_db()
    assert (batch.imported_count, batch.skipped_count, batch.rows) == (1, 1, [])
    page = admin_client.get(response["Location"]).content.decode()
    assert "Импортировано учеников: 1, пропущено: 1." in page


def test_second_submit_does_not_import_twice(admin_client):
    batch = upload(admin_client, [["Каримов Алишер", "", "", "", "", "", ""]])
    admin_client.post(batch.get_absolute_url(), {"action": "import"})
    response = admin_client.post(batch.get_absolute_url(), {"action": "import"})
    assert response.status_code == 302
    assert Student.objects.count() == 1


def test_remapping_columns(admin_client):
    batch = upload(
        admin_client,
        [["Каримов", "Алишер"]],
        header=["Колонка А", "Колонка Б"],
    )
    assert batch.mapping == ["", ""]
    page = admin_client.get(batch.get_absolute_url()).content.decode()
    assert "Выберите столбец" in page
    admin_client.post(
        batch.get_absolute_url(),
        {"action": "map", "column-0": "last_name", "column-1": "first_name"},
    )
    batch.refresh_from_db()
    assert batch.mapping == ["last_name", "first_name"]
    # Unknown keys and a field chosen twice are dropped.
    admin_client.post(
        batch.get_absolute_url(), {"action": "map", "column-0": "evil", "column-1": "evil"}
    )
    batch.refresh_from_db()
    assert batch.mapping == ["", ""]


def test_bad_file_is_refused_in_the_form(admin_client):
    response = admin_client.post(
        reverse("students:student_import"),
        {"file": SimpleUploadedFile("x.xlsx", b"not a zip")},
    )
    assert response.status_code == 200
    assert StudentImport.objects.count() == 0
    assert "Excel" in response.content.decode()


def test_preview_queries_do_not_grow_with_rows(admin_client):
    small = upload(admin_client, [["Каримов Алишер", "", "", "", "", "", ""]])
    big = upload(
        admin_client,
        [
            [f"Фамилия{index} Имя{index}", "", "", "", f"90 000 00 {index:02d}", "", ""]
            for index in range(60)
        ],
    )
    counts = []
    for batch in (small, big):
        with CaptureQueriesContext(connection) as queries:
            admin_client.get(batch.get_absolute_url())
        counts.append(len(queries))
    assert counts[0] == counts[1]
