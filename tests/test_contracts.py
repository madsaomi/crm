"""Contracts (apps.contracts, SPEC §5.10): statuses and dates, the number,
the scan (type, size, protected serving), the student card region by role,
the role × action matrix, and the «Contracts without a signature» column of
the manager's home page.

September 2026 (Mon/Wed/Fri) is the month the group opens.
"""

import datetime

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.accounts.roles import Role
from apps.attendance import services as attendance
from apps.catalog.models import Branch, Direction, Level, Room
from apps.contracts import links, services
from apps.contracts.card_regions import student_contracts_region
from apps.contracts.models import Contract, ContractStatus
from apps.contracts.policy import history_withheld_fields
from apps.contracts.tables import student_contracts
from apps.core.versions import record_version
from apps.groups.models import Enrollment, Group
from apps.groups.services import enroll, leave, save_group, transfer
from apps.groups.weekdays import MWF
from apps.manager_home.my_groups import my_groups_rows
from apps.students.models import Student
from apps.ui.history import _hidden_entirely, history_entries

pytestmark = pytest.mark.django_db

D = datetime.date
T = datetime.time
SEPTEMBER = D(2026, 9, 1)
SIGNED_ON = D(2026, 9, 2)
PDF = b"%PDF-1.4 signed contract"
CONTENT = {
    "pdf": PDF,
    "jpg": b"\xff\xd8\xff\xe0 jpeg",
    "jpeg": b"\xff\xd8\xff\xe0 jpeg",
    "png": b"\x89PNG\r\n\x1a\n png",
}


@pytest.fixture(autouse=True)
def media_root(settings, tmp_path):
    """Uploads go to a temporary MEDIA_ROOT, never to the working tree."""
    settings.MEDIA_ROOT = tmp_path


def upload(name: str = "signed.pdf", content: bytes = PDF):
    return SimpleUploadedFile(name, content, content_type="application/pdf")


@pytest.fixture
def world(make_user):
    branch = Branch.objects.create(name="Сараев")
    direction = Direction.objects.create(name="IELTS")
    level = Level.objects.create(direction=direction, name="Pre")
    room = Room.objects.create(branch=branch, name="101", capacity=12)
    teacher = make_user("aysulu", Role.TEACHER, first_name="Aysulu")
    manager = make_user("mgr", Role.MANAGER, first_name="Dilnoza")
    admin = make_user("boss", Role.ADMIN)
    supporter = make_user("sup", Role.SUPPORTER)

    def make_group(**fields):
        values = {
            "direction": direction,
            "level": level,
            "teacher": teacher,
            "room": room,
            "weekdays": MWF,
            "start_time": T(9, 0),
            "duration_minutes": 90,
            "start_date": SEPTEMBER,
            "end_date": D(2026, 12, 31),
            "capacity": 12,
            "monthly_price": 690_000,
            "responsible_manager": manager,
        }
        values.update(fields)
        saved = save_group(Group(**values), by=manager)
        attendance.open_month(saved, year=2026, month=9, by=manager)
        return saved

    group = make_group()
    counter = iter(range(100, 10_000))

    def student(last="Иванов", **extra):
        return Student.objects.create(last_name=last, first_name="Тимур", **extra)

    def enrol(who, number=None, grp=group, start=None):
        return enroll(
            who,
            grp,
            contract_number=number or f"LS-{next(counter)}",
            start_date=start or D(2026, 9, 2),
            by=manager,
        )

    def contract(
        who,
        number,
        *,
        status=ContractStatus.FORMED,
        signed_on=None,
        terminated_on=None,
        comment="",
        scan=None,
    ):
        return services.create_contract(
            who,
            number=number,
            status=status,
            signed_on=signed_on,
            terminated_on=terminated_on,
            comment=comment,
            scan=scan,
            by=manager,
        )

    def sign(enrollment, *, scan=None):
        return contract(
            enrollment.student,
            enrollment.contract_number,
            status=ContractStatus.SIGNED,
            signed_on=SIGNED_ON,
            scan=scan,
        )

    return {
        "group": group,
        "make_group": make_group,
        "teacher": teacher,
        "manager": manager,
        "admin": admin,
        "supporter": supporter,
        "student": student,
        "enrol": enrol,
        "contract": contract,
        "sign": sign,
    }


def ready_contract(w, last="Иванов", *, number=None, scan=None):
    """A student with an enrollment and a signed contract for its number."""
    pupil = w["student"](last)
    enrollment = w["enrol"](pupil, number)
    contract = w["sign"](enrollment, scan=scan)
    return pupil, enrollment, contract


def test_create_contract_locks_in_the_project_order(world, locked_models):
    enrollment = world["enrol"](world["student"]())
    locked_models.clear()

    world["contract"](enrollment.student, enrollment.contract_number)

    locked_models.assert_in_order()


# --- the model ---------------------------------------------------------------------


def test_formed_contract_needs_no_dates(world):
    enrollment = world["enrol"](world["student"]())
    contract = world["contract"](enrollment.student, enrollment.contract_number)
    assert contract.status == ContractStatus.FORMED
    assert (contract.signed_on, contract.terminated_on) == (None, None)


def test_signed_contract_needs_the_signing_date(world):
    enrollment = world["enrol"](world["student"]())
    with pytest.raises(ValidationError) as error:
        world["contract"](
            enrollment.student, enrollment.contract_number, status=ContractStatus.SIGNED
        )
    assert "signed_on" in error.value.message_dict
    contract = world["sign"](enrollment)
    assert contract.signed_on == SIGNED_ON


def test_terminated_contract_needs_the_termination_date(world):
    enrollment = world["enrol"](world["student"]())
    with pytest.raises(ValidationError) as missing:
        world["contract"](
            enrollment.student, enrollment.contract_number, status=ContractStatus.TERMINATED
        )
    assert "terminated_on" in missing.value.message_dict
    contract = world["contract"](
        enrollment.student,
        enrollment.contract_number,
        status=ContractStatus.TERMINATED,
        terminated_on=D(2026, 10, 1),
    )
    assert contract.terminated_on == D(2026, 10, 1)


def test_termination_cannot_be_before_signing(world):
    enrollment = world["enrol"](world["student"]())
    with pytest.raises(ValidationError) as error:
        world["contract"](
            enrollment.student,
            enrollment.contract_number,
            status=ContractStatus.TERMINATED,
            signed_on=SIGNED_ON,
            terminated_on=D(2026, 9, 1),
        )
    assert "terminated_on" in error.value.message_dict


def test_number_is_stored_uppercase_without_spaces(world):
    pupil = world["student"]()
    enrollment = world["enrol"](pupil, "ls5-598")
    contract = world["contract"](pupil, "  ls5-598  ")
    assert contract.number == "LS5-598"
    assert enrollment.contract_number == "LS5-598"


def test_number_must_be_on_an_enrollment_of_the_student(world):
    pupil = world["student"]()
    world["enrol"](pupil, "LS-1")
    with pytest.raises(ValidationError) as error:
        world["contract"](pupil, "LS-2")
    assert "number" in error.value.message_dict


def test_one_live_contract_per_student_and_number(world):
    pupil = world["student"]()
    enrollment = world["enrol"](pupil)
    first = world["contract"](pupil, enrollment.contract_number)
    with pytest.raises(ValidationError):
        world["contract"](pupil, enrollment.contract_number)
    services.archive_contract(first, reason="Ошибка", by=world["manager"])
    second = world["contract"](pupil, enrollment.contract_number)
    assert second.pk != first.pk


def test_same_number_for_two_students_is_allowed(world):
    one = world["enrol"](world["student"]("Первый"), "LS-9")
    first = world["contract"](one.student, "LS-9")
    leave(one, end_date=D(2026, 9, 10), left_reason="Перешёл", by=world["manager"])
    two = world["enrol"](world["student"]("Второй"), "LS-9")
    second = world["contract"](two.student, "LS-9")
    assert first.pk != second.pk


# --- the scan ----------------------------------------------------------------------


def test_scan_is_saved_under_the_student_folder(world):
    pupil, _enrollment, contract = ready_contract(world, scan=upload())
    assert contract.scan.name == f"contracts/{pupil.pk}/signed.pdf"
    assert contract.scan.storage.exists(contract.scan.name)


@pytest.mark.parametrize("name", ["scan.txt", "scan.exe", "scan.docx", "scan"])
def test_only_pdf_jpg_and_png_are_accepted(world, name):
    enrollment = world["enrol"](world["student"]())
    with pytest.raises(ValidationError) as error:
        world["contract"](
            enrollment.student,
            enrollment.contract_number,
            status=ContractStatus.SIGNED,
            signed_on=SIGNED_ON,
            scan=upload(name, b"not a scan"),
        )
    assert "scan" in error.value.message_dict


@pytest.mark.parametrize("name", ["scan.pdf", "scan.jpg", "scan.jpeg", "scan.png"])
def test_allowed_scan_types_are_accepted(world, name):
    enrollment = world["enrol"](world["student"]())
    contract = world["contract"](
        enrollment.student,
        enrollment.contract_number,
        status=ContractStatus.SIGNED,
        signed_on=SIGNED_ON,
        scan=upload(name, CONTENT[name.rsplit(".", 1)[1]]),
    )
    assert contract.scan.name.endswith(name)


def test_scan_over_ten_megabytes_is_refused(world, monkeypatch):
    monkeypatch.setattr("apps.contracts.models.MAX_SCAN_BYTES", 5)
    enrollment = world["enrol"](world["student"]())
    with pytest.raises(ValidationError) as error:
        world["contract"](
            enrollment.student,
            enrollment.contract_number,
            status=ContractStatus.SIGNED,
            signed_on=SIGNED_ON,
            scan=upload(content=b"more than five bytes"),
        )
    assert "scan" in error.value.message_dict


def test_history_shows_the_scan_by_file_name_not_path(world):
    _pupil, _enrollment, contract = ready_contract(world, scan=upload())
    entries = history_entries(contract)
    shown = " ".join(f"{change.old} {change.new}" for entry in entries for change in entry.changes)
    assert "signed.pdf" in shown
    assert "contracts/" not in shown


# --- the protected scan view --------------------------------------------------------


@pytest.fixture
def contract_with_scan(world):
    pupil, enrollment, contract = ready_contract(world, scan=upload())
    return {**world, "pupil": pupil, "enrollment": enrollment, "contract": contract}


@pytest.mark.parametrize("role", ["admin", "manager"])
def test_scan_is_served_to_admin_and_manager(client, contract_with_scan, role):
    client.force_login(contract_with_scan[role])
    response = client.get(links.scan_url(contract_with_scan["contract"].pk))
    assert response.status_code == 200
    assert b"".join(response.streaming_content) == PDF
    assert response["Content-Type"] == "application/pdf"


@pytest.mark.parametrize("role", ["teacher", "supporter"])
def test_scan_is_forbidden_to_teacher_and_supporter(client, contract_with_scan, role):
    client.force_login(contract_with_scan[role])
    response = client.get(links.scan_url(contract_with_scan["contract"].pk))
    assert response.status_code == 403


def test_scan_redirects_an_anonymous_visitor_to_sign_in(client, contract_with_scan):
    response = client.get(links.scan_url(contract_with_scan["contract"].pk))
    assert response.status_code == 302
    assert reverse("login") in response["Location"]


def test_scan_of_a_missing_contract_or_without_a_file_is_404(client, world):
    client.force_login(world["manager"])
    assert client.get(links.scan_url(999_999)).status_code == 404
    enrollment = world["enrol"](world["student"]())
    contract = world["contract"](enrollment.student, enrollment.contract_number)
    assert client.get(links.scan_url(contract.pk)).status_code == 404


def test_scan_is_not_reachable_through_the_media_url(client, contract_with_scan):
    client.force_login(contract_with_scan["manager"])
    contract = contract_with_scan["contract"]
    response = client.get(f"/media/{contract.scan.name}")
    assert response.status_code == 404


# --- the student card region --------------------------------------------------------


def test_region_lists_contracts_and_missing_numbers(contract_with_scan):
    contract_with_scan["enrol"](
        contract_with_scan["pupil"],
        "LS-77",
        grp=contract_with_scan["make_group"](start_time=T(14, 0)),
    )
    region = student_contracts_region(contract_with_scan["pupil"], contract_with_scan["manager"])
    assert region is not None
    assert [row["contract"].pk for row in region.context["contracts"].rows] == [
        contract_with_scan["contract"].pk
    ]
    assert [item["number"] for item in region.context["contracts"].missing] == ["LS-77"]
    assert {type(record) for record in region.history_records} == {Contract}


def test_no_missing_number_when_a_live_contract_exists(contract_with_scan):
    table = student_contracts(
        contract_with_scan["pupil"],
        can_change=True,
        can_restore=True,
    )
    assert table.missing == []


@pytest.mark.parametrize("role", ["teacher", "supporter"])
def test_region_and_history_are_hidden_from_teacher_and_supporter(client, contract_with_scan, role):
    contract = contract_with_scan["contract"]
    user = contract_with_scan[role]
    assert student_contracts_region(contract.student, user) is None
    withheld = history_withheld_fields(user)
    assert {"number", "status", "scan"} <= withheld[Contract]
    client.force_login(user)
    response = client.get(contract.student.get_absolute_url())
    assert response.status_code == 200
    content = response.content.decode()
    # A supporter sees the enrollment's contract number (groups.policy), but no
    # contracts region; a teacher sees neither.
    if role == "teacher":
        assert contract.number not in content
    assert "student-contracts" not in content
    assert links.scan_url(contract.pk) not in content
    entries = history_entries(contract, withheld=withheld)
    # Every shown field is withheld, so not even the entry's subject reaches
    # the reader (it would name the contract by its number).
    assert entries == []


@pytest.mark.parametrize("role", ["admin", "manager"])
def test_region_is_shown_to_admin_and_manager(client, contract_with_scan, role):
    client.force_login(contract_with_scan[role])
    contract = contract_with_scan["contract"]
    response = client.get(contract.student.get_absolute_url())
    content = response.content.decode()
    assert response.status_code == 200
    assert "student-contracts" in content
    assert contract.number in content
    assert links.scan_url(contract.pk) in content
    assert links.update_url(contract.pk) in content


def test_cancelled_contract_is_muted_with_its_reason_and_restore(client, contract_with_scan):
    contract = contract_with_scan["contract"]
    services.archive_contract(contract, reason="Ошибка", by=contract_with_scan["manager"])
    client.force_login(contract_with_scan["admin"])
    content = client.get(contract.student.get_absolute_url()).content.decode()
    assert "Ошибка" in content
    assert links.restore_url(contract.pk) in content


# --- screens and the role × action matrix -------------------------------------------


@pytest.fixture
def screen_world(world):
    pupil = world["student"]()
    enrollment = world["enrol"](pupil, "LS-101")
    contract = world["sign"](enrollment, scan=upload())
    other = world["student"]("Петров")
    world["enrol"](other, "LS-103", grp=world["make_group"](start_time=T(14, 0)))
    archived = world["contract"](other, "LS-103", status=ContractStatus.SIGNED, signed_on=SIGNED_ON)
    services.archive_contract(archived, reason="Лишний", by=world["manager"])
    world["enrol"](pupil, "LS-102", grp=world["make_group"](start_time=T(16, 0)))
    return {
        **world,
        "pupil": pupil,
        "enrollment": enrollment,
        "contract": contract,
        "archived": archived,
    }


def _requests(s):
    pupil, contract, archived = s["pupil"], s["contract"], s["archived"]
    return {
        "create_form": (
            "get",
            links.create_url(pupil.pk, "LS-102", next_url=pupil.get_absolute_url()),
            {},
        ),
        "create_save": (
            "post",
            reverse("contracts:student_contract_create", args=[pupil.pk]),
            {"number": "LS-102", "status": ContractStatus.FORMED},
        ),
        "update_form": ("get", links.update_url(contract.pk), {}),
        "update_save": (
            "post",
            links.update_url(contract.pk),
            {"status": ContractStatus.SIGNED, "signed_on": "2026-09-10"},
        ),
        "archive_form": ("get", links.archive_url(contract.pk), {}),
        "archive_save": ("post", links.archive_url(contract.pk), {"archive_reason": "Ошибка"}),
        "restore": ("post", links.restore_url(archived.pk), {}),
        "scan": ("get", links.scan_url(contract.pk), {}),
    }


def _state():
    return sorted(Contract.all_objects.values_list("pk", "status", "archived_at", "archive_reason"))


READ_ONLY = {"create_form", "update_form", "archive_form", "scan"}
RESTORE_ONLY = {"restore"}


def _check(s, action, response):
    if action == "create_form":
        form = response.context["form"]
        assert form.initial["number"] == "LS-102"
        assert form.fields["number"].disabled is False
    elif action == "create_save":
        assert Contract.objects.filter(student=s["pupil"], number="LS-102").exists()
    elif action == "update_form":
        assert response.status_code == 200
        assert response.context["form"].fields["number"].disabled is True
    elif action == "update_save":
        changed = Contract.objects.get(pk=s["contract"].pk)
        assert (changed.status, changed.signed_on) == (ContractStatus.SIGNED, D(2026, 9, 10))
    elif action == "archive_form":
        assert "archive_reason" in response.context["form"].fields
    elif action == "archive_save":
        assert not Contract.objects.filter(pk=s["contract"].pk).exists()
        assert Contract.all_objects.get(pk=s["contract"].pk).archive_reason == "Ошибка"
    elif action == "restore":
        restored = Contract.all_objects.get(pk=s["archived"].pk)
        assert not restored.is_archived and restored.archive_reason == ""
    elif action == "scan":
        assert response.status_code == 200
    else:  # pragma: no cover
        raise AssertionError(action)


ACTIONS = [
    "create_form",
    "create_save",
    "update_form",
    "update_save",
    "archive_form",
    "archive_save",
    "restore",
    "scan",
]


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize(
    ("role", "allowed"),
    [("admin", True), ("manager", True), ("teacher", False), ("supporter", False)],
)
def test_role_action_matrix(client, screen_world, role, allowed, action):
    """Each role × each action: the result, not only the status. Restoring is
    reserved for administrators (SPEC §6.1)."""
    if action in RESTORE_ONLY and role == "manager":
        allowed = False
    client.force_login(screen_world[role])
    method, path, data = _requests(screen_world)[action]
    before = _state()
    if allowed and action in {"update_save", "archive_save"}:
        data["record_version"] = client.get(path).context["form"].initial["record_version"]
    response = getattr(client, method)(path, data)
    if not allowed:
        assert response.status_code == 403
        assert _state() == before
        return
    assert response.status_code in (200, 302), response.content[:300]
    if action in READ_ONLY:
        assert _state() == before
    _check(screen_world, action, response)


@pytest.mark.parametrize("action", ACTIONS)
def test_anonymous_goes_to_sign_in(client, screen_world, action):
    method, path, data = _requests(screen_world)[action]
    before = _state()
    response = getattr(client, method)(path, data)
    assert response.status_code == 302
    assert reverse("login") in response["Location"]
    assert _state() == before


def test_update_form_keeps_the_number_and_does_not_link_the_media_file(client, contract_with_scan):
    contract = contract_with_scan["contract"]
    client.force_login(contract_with_scan["manager"])
    content = client.get(links.update_url(contract.pk)).content.decode()
    assert 'name="number"' in content
    assert "disabled" in content
    assert "/media/" not in content
    assert contract.scan.name not in content


def test_form_errors_are_shown_next_to_fields(client, world):
    enrollment = world["enrol"](world["student"]())
    client.force_login(world["manager"])
    response = client.post(
        reverse("contracts:student_contract_create", args=[enrollment.student.pk]),
        {"number": enrollment.contract_number, "status": ContractStatus.SIGNED},
    )
    assert response.status_code == 200
    assert response.context["form"].errors["signed_on"]


def test_cancelled_contract_cannot_be_edited_or_cancelled_again(client, screen_world):
    archived = screen_world["archived"]
    client.force_login(screen_world["manager"])
    assert client.get(links.update_url(archived.pk)).status_code == 404
    assert client.get(links.archive_url(archived.pk)).status_code == 404


# --- the manager's home page --------------------------------------------------------


def _row(w, group, user=None):
    user = user or w["manager"]
    rows = my_groups_rows(user, today=D(2026, 9, 20), everyone=True)
    return next(row for row in rows if row.group.pk == group.pk)


def test_unsigned_contracts_count_only_signed_contracts(world):
    group = world["group"]
    unsigned = world["enrol"](world["student"]("Без"), "LS-201")
    formed = world["enrol"](world["student"]("Черновик"), "LS-202")
    signed = world["enrol"](world["student"]("Подписал"), "LS-203")
    world["contract"](formed.student, formed.contract_number)
    world["sign"](signed)
    assert _row(world, group).unsigned_contracts == 2
    world["sign"](unsigned)
    assert _row(world, group).unsigned_contracts == 1


def test_unsigned_contracts_count_enrollments_without_a_number(world):
    group = world["group"]
    enrollment = world["enrol"](world["student"]("Безномера"), "LS-204")
    world["sign"](enrollment)
    Enrollment.objects.filter(pk=enrollment.pk).update(contract_number="")
    # A contract for the old number cannot help an enrollment that has none.
    assert _row(world, group).unsigned_contracts == 1


def test_cancelled_contract_leaves_the_enrollment_unsigned(world):
    group = world["group"]
    enrollment = world["enrol"](world["student"]("Отменён"), "LS-205")
    contract = world["sign"](enrollment)
    services.archive_contract(contract, reason="Ошибка", by=world["manager"])
    assert _row(world, group).unsigned_contracts == 1


def test_contract_stays_with_the_number_after_a_transfer(world):
    manager, first = world["manager"], world["group"]
    second = save_group(
        Group(
            direction=first.direction,
            level=first.level,
            teacher=world["teacher"],
            room=first.room,
            weekdays=MWF,
            start_time=T(14, 0),
            duration_minutes=90,
            start_date=SEPTEMBER,
            end_date=D(2026, 12, 31),
            capacity=12,
            monthly_price=690_000,
        ),
        by=manager,
    )
    attendance.open_month(second, year=2026, month=9, by=manager)
    pupil = world["student"]()
    enrollment = world["enrol"](pupil, "LS-206")
    world["sign"](enrollment)
    transfer(enrollment, second, start_date=D(2026, 9, 15), by=manager)
    assert _row(world, second).unsigned_contracts == 0


def test_home_page_shows_the_count_and_no_placeholder(client, world):
    group = world["group"]
    world["enrol"](world["student"]("Без"), "LS-207")
    world["sign"](world["enrol"](world["student"]("Подписал"), "LS-208"))
    client.force_login(world["manager"])
    content = client.get(reverse("dashboard:home")).content.decode()
    assert "<th" in content and "Договоры без подписи" in content
    assert "Появится с договорами" not in content
    assert _row(world, group).unsigned_contracts == 1


def test_contract_query_count_does_not_grow(client, world):
    world["enrol"](world["student"]("Первый"), "LS-209")
    client.force_login(world["manager"])
    with CaptureQueriesContext(connection) as few:
        content = client.get(reverse("dashboard:home"), {"all": "1"}).content.decode()
    assert "Договоры без подписи" in content
    for index in range(5):
        enrollment = world["enrol"](world["student"](f"Ещё{index}"), f"LS-30{index}")
        if index % 2:
            world["sign"](enrollment)
    with CaptureQueriesContext(connection) as many:
        client.get(reverse("dashboard:home"), {"all": "1"})
    assert len(many) == len(few)


# --- review 08-1: file content, missing files, replacing, headers ---------------------


def _signed_kwargs(enrollment, scan):
    return {
        "number": enrollment.contract_number,
        "status": ContractStatus.SIGNED,
        "signed_on": SIGNED_ON,
        "scan": scan,
    }


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("virus.pdf", b"MZ\x90\x00 an executable"),
        ("page.pdf", b"<html><script>alert(1)</script></html>"),
        ("photo.png", CONTENT["jpg"]),
        ("photo.jpg", CONTENT["png"]),
        ("empty.pdf", b""),
    ],
)
def test_scan_content_must_match_its_extension(world, name, content):
    """S8-01: a renamed file is refused, whatever its extension says."""
    enrollment = world["enrol"](world["student"]())
    with pytest.raises(ValidationError) as error:
        services.create_contract(
            enrollment.student, **_signed_kwargs(enrollment, upload(name, content)), by=None
        )
    assert "scan" in error.value.message_dict
    assert not Contract.objects.exists()


def test_scan_extension_check_is_case_insensitive(world):
    enrollment = world["enrol"](world["student"]())
    contract = services.create_contract(
        enrollment.student, **_signed_kwargs(enrollment, upload("SCAN.PDF")), by=None
    )
    assert contract.scan.name.endswith("SCAN.PDF")


def test_contract_with_a_missing_scan_file_can_be_changed_and_restored(client, world):
    """S8-02: validation never opens a stored file, so a lost file is no 500."""
    _pupil, _enrollment, contract = ready_contract(world, scan=upload())
    contract.scan.storage.delete(contract.scan.name)
    assert not contract.scan.storage.exists(contract.scan.name)
    client.force_login(world["manager"])
    response = client.post(
        links.update_url(contract.pk),
        {
            "status": ContractStatus.SIGNED,
            "signed_on": "2026-09-10",
            "comment": "Проверка",
            "record_version": record_version(contract),
        },
    )
    assert response.status_code == 302
    changed = Contract.objects.get(pk=contract.pk)
    assert changed.comment == "Проверка"
    assert changed.scan.name == contract.scan.name  # the record keeps its (lost) scan
    services.archive_contract(changed, reason="Ошибка", by=world["manager"])
    assert services.restore_contract(changed, by=world["admin"]) is True
    assert client.get(links.scan_url(contract.pk)).status_code == 404


def test_replacing_a_scan_deletes_the_old_file_after_commit(
    world, django_capture_on_commit_callbacks
):
    """S8-05: the old file goes only when the transaction commits."""
    _pupil, _enrollment, contract = ready_contract(world, scan=upload())
    old = contract.scan.name
    storage = contract.scan.storage
    terms = services.ContractTerms(
        status=ContractStatus.SIGNED,
        signed_on=SIGNED_ON,
        terminated_on=None,
        comment="",
        scan=upload("new.pdf"),
    )
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        changed = services.update_contract(contract, terms=terms, by=world["manager"])
    assert changed.scan.name != old
    assert storage.exists(old) and storage.exists(changed.scan.name)
    for callback in callbacks:
        callback()
    assert not storage.exists(old)
    assert storage.exists(changed.scan.name)


def test_keeping_the_scan_keeps_the_file(world, django_capture_on_commit_callbacks):
    _pupil, _enrollment, contract = ready_contract(world, scan=upload())
    terms = services.ContractTerms(
        status=ContractStatus.SIGNED,
        signed_on=SIGNED_ON,
        terminated_on=None,
        comment="Без нового файла",
        scan=contract.scan,  # what a form hands back when nothing is uploaded
    )
    with django_capture_on_commit_callbacks(execute=True):
        changed = services.update_contract(contract, terms=terms, by=world["manager"])
    assert changed.scan.name == contract.scan.name
    assert changed.scan.storage.exists(changed.scan.name)


def _save_then_fail(monkeypatch):
    original = Contract.save_as

    def failing(self, *args, **kwargs):
        original(self, *args, **kwargs)  # the file is written here
        raise RuntimeError("the transaction fails")

    monkeypatch.setattr(Contract, "save_as", failing)


def test_a_failed_save_leaves_no_new_file(world, monkeypatch):
    """S8-05: the file uploaded by a save that fails is deleted again."""
    _pupil, _enrollment, contract = ready_contract(world, scan=upload())
    storage = contract.scan.storage
    folder = f"contracts/{contract.student_id}"
    _save_then_fail(monkeypatch)
    terms = services.ContractTerms(
        status=ContractStatus.SIGNED,
        signed_on=SIGNED_ON,
        terminated_on=None,
        comment="",
        scan=upload("new.pdf"),
    )
    with pytest.raises(RuntimeError):
        services.update_contract(contract, terms=terms, by=world["manager"])
    assert storage.listdir(folder)[1] == ["signed.pdf"]
    assert storage.exists(contract.scan.name)


def test_a_failed_create_leaves_no_file(world, monkeypatch):
    enrollment = world["enrol"](world["student"]())
    _save_then_fail(monkeypatch)
    with pytest.raises(RuntimeError):
        services.create_contract(
            enrollment.student, **_signed_kwargs(enrollment, upload("new.pdf")), by=None
        )
    storage = Contract._meta.get_field("scan").storage
    folder = f"contracts/{enrollment.student_id}"
    assert not storage.exists(folder) or storage.listdir(folder)[1] == []


def test_scan_is_served_as_a_private_download(client, contract_with_scan):
    """S8-06: attachment, no caching, no sniffing."""
    client.force_login(contract_with_scan["manager"])
    response = client.get(links.scan_url(contract_with_scan["contract"].pk))
    assert response["Content-Disposition"].startswith("attachment")
    assert "signed.pdf" in response["Content-Disposition"]
    assert response["Cache-Control"] == "private, no-store"
    assert response["X-Content-Type-Options"] == "nosniff"


# --- review 08-1: states that do not fit together ---------------------------------------


def test_formed_contract_drops_a_signing_date(world):
    enrollment = world["enrol"](world["student"]())
    contract = world["contract"](
        enrollment.student, enrollment.contract_number, signed_on=SIGNED_ON
    )
    assert contract.status == ContractStatus.FORMED
    assert contract.signed_on is None


def test_signed_contract_drops_a_termination_date(world):
    enrollment = world["enrol"](world["student"]())
    contract = world["contract"](
        enrollment.student,
        enrollment.contract_number,
        status=ContractStatus.SIGNED,
        signed_on=SIGNED_ON,
        terminated_on=D(2026, 10, 1),
    )
    assert contract.terminated_on is None
    # Changing the status back to «formed» clears both dates.
    terms = services.ContractTerms(ContractStatus.FORMED, SIGNED_ON, None, "", None)
    changed = services.update_contract(contract, terms=terms, by=world["manager"])
    assert (changed.signed_on, changed.terminated_on) == (None, None)


def test_terminated_contract_keeps_both_dates(world):
    enrollment = world["enrol"](world["student"]())
    contract = world["contract"](
        enrollment.student,
        enrollment.contract_number,
        status=ContractStatus.TERMINATED,
        signed_on=SIGNED_ON,
        terminated_on=D(2026, 10, 1),
    )
    assert (contract.signed_on, contract.terminated_on) == (SIGNED_ON, D(2026, 10, 1))


def test_no_contract_for_an_archived_student(world):
    enrollment = world["enrol"](world["student"]())
    pupil = enrollment.student
    pupil.archive(by=world["manager"])
    with pytest.raises(ValidationError):
        world["contract"](pupil, enrollment.contract_number)
    assert not Contract.all_objects.exists()


def test_number_must_be_on_an_active_enrollment(world):
    enrollment = world["enrol"](world["student"](), "LS-55")
    leave(enrollment, end_date=D(2026, 9, 10), left_reason="Ушёл", by=world["manager"])
    with pytest.raises(ValidationError) as error:
        world["contract"](enrollment.student, "LS-55")
    assert "number" in error.value.message_dict


def test_transferred_number_is_on_the_new_active_enrollment(world):
    first = world["enrol"](world["student"](), "LS-56")
    other = world["make_group"](start_time=T(14, 0))
    transfer(first, other, start_date=D(2026, 9, 15), by=world["manager"])
    assert world["contract"](first.student, "LS-56").number == "LS-56"


# --- review 08-1: uploads through the forms, restoring, history policy ----------------------


def test_forms_are_multipart(client, contract_with_scan):
    client.force_login(contract_with_scan["manager"])
    pupil, contract = contract_with_scan["pupil"], contract_with_scan["contract"]
    for url in (links.create_url(pupil.pk, "LS-1"), links.update_url(contract.pk)):
        assert 'enctype="multipart/form-data"' in client.get(url).content.decode()


def test_create_form_uploads_a_scan(client, world):
    enrollment = world["enrol"](world["student"](), "LS-401")
    client.force_login(world["manager"])
    response = client.post(
        reverse("contracts:student_contract_create", args=[enrollment.student.pk]),
        {
            "number": "LS-401",
            "status": ContractStatus.SIGNED,
            "signed_on": "2026-09-05",
            "scan": upload("paper.pdf"),
        },
    )
    assert response.status_code == 302
    contract = Contract.objects.get(number="LS-401")
    assert contract.scan.name == f"contracts/{enrollment.student.pk}/paper.pdf"
    assert contract.scan.read() == PDF


def test_create_form_refuses_a_renamed_file(client, world):
    enrollment = world["enrol"](world["student"](), "LS-402")
    client.force_login(world["manager"])
    response = client.post(
        reverse("contracts:student_contract_create", args=[enrollment.student.pk]),
        {
            "number": "LS-402",
            "status": ContractStatus.FORMED,
            "scan": upload("evil.pdf", b"<html>"),
        },
    )
    assert response.status_code == 200
    assert response.context["form"].errors["scan"]
    assert not Contract.objects.exists()


def test_update_form_replaces_the_scan(client, world, django_capture_on_commit_callbacks):
    _pupil, _enrollment, contract = ready_contract(world, scan=upload())
    old = contract.scan.name
    client.force_login(world["manager"])
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(
            links.update_url(contract.pk),
            {
                "status": ContractStatus.SIGNED,
                "signed_on": "2026-09-05",
                "scan": upload("second.pdf", PDF + b" v2"),
                "record_version": record_version(contract),
            },
        )
    assert response.status_code == 302
    changed = Contract.objects.get(pk=contract.pk)
    assert changed.scan.name.endswith("second.pdf")
    assert changed.scan.read() == PDF + b" v2"
    assert not changed.scan.storage.exists(old)


def test_update_form_without_a_file_keeps_the_scan(client, world):
    _pupil, _enrollment, contract = ready_contract(world, scan=upload())
    client.force_login(world["manager"])
    client.post(
        links.update_url(contract.pk),
        {
            "status": ContractStatus.SIGNED,
            "signed_on": "2026-09-05",
            "comment": "x",
            "record_version": record_version(contract),
        },
    )
    changed = Contract.objects.get(pk=contract.pk)
    assert changed.scan.name == contract.scan.name
    assert changed.comment == "x"


def test_restore_is_refused_when_a_live_contract_has_the_number(client, world):
    enrollment = world["enrol"](world["student"](), "LS-403")
    pupil = enrollment.student
    first = world["contract"](pupil, "LS-403")
    services.archive_contract(first, reason="Ошибка", by=world["manager"])
    second = world["contract"](pupil, "LS-403")
    with pytest.raises(ValidationError):
        services.restore_contract(first, by=world["admin"])
    client.force_login(world["admin"])
    response = client.post(links.restore_url(first.pk))
    assert response.status_code < 500
    assert Contract.all_objects.get(pk=first.pk).is_archived
    assert Contract.all_objects.get(pk=first.pk).archive_reason == "Ошибка"
    assert Contract.objects.get(pk=second.pk)


def test_history_policy_hides_only_contract_rows_from_a_teacher(world):
    """The «hidden entirely» rule must not swallow groups or enrollments."""
    withheld = history_withheld_fields(world["teacher"])
    assert set(withheld) == {Contract}
    assert _hidden_entirely(Contract, withheld[Contract]) is True
    for model in (Group, Enrollment):
        assert _hidden_entirely(model, withheld.get(model, frozenset())) is False
    assert history_withheld_fields(world["manager"]) == {}
