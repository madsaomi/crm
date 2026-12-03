from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from io import BytesIO
from threading import Barrier

import pytest
from django.contrib.auth import authenticate
from django.db import connection, connections
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone, translation
from openpyxl import load_workbook

from apps.accounts.roles import Role
from apps.attendance.models import Attendance, AttendanceStatus, Lesson
from apps.attendance.services import cancel_lesson, open_month, replan_lesson
from apps.audit.models import AuditEvent, EventKind
from apps.billing.models import Payment, PaymentMethod
from apps.catalog.models import Branch, Direction
from apps.contracts.models import Contract
from apps.groups.models import Enrollment
from apps.students.models import Student
from apps.ui.history import Action
from tests.test_groups import make_group, world  # noqa: F401

pytestmark = pytest.mark.django_db
PASSWORD = "pass-12345"
EXPORTS = (
    ("students:student_list", "students:student_export"),
    ("groups:group_list", "groups:group_export"),
    ("billing:debtor_list", "billing:debtor_export"),
    ("billing:payment_list", "billing:payment_export"),
)


@pytest.fixture
def admin_user(client, make_user):
    user = make_user("auditor", Role.ADMIN)
    client.force_login(user)
    return user


def student(last_name="Student", **fields):
    return Student.objects.create(last_name=last_name, first_name="Example", **fields)


def records(response):
    return [row["object"] for row in response.context["rows"]]


def journal(client, **params):
    return client.get(reverse("audit:journal"), params)


def test_journal_merges_models_and_events(client, admin_user):
    direction = Direction.objects.create(name="Journal direction")
    pupil = student()
    branch = Branch(name="Original branch")
    branch.save_as(admin_user)
    branch.name = "Renamed branch"
    branch.save_as(admin_user)
    branch.archive(by=admin_user)
    branch.restore(by=admin_user)
    client.get(pupil.get_absolute_url())

    with translation.override("en"):
        rows = records(journal(client))
        assert [row.at for row in rows] == sorted((row.at for row in rows), reverse=True)
        assert rows[0].event.kind == EventKind.VIEW
        assert [row.action for row in rows if row.target == branch.name] == [
            Action.RESTORED.label,
            Action.ARCHIVED.label,
            Action.CHANGED.label,
        ]
        assert direction.name in {row.target for row in rows}
        assert any(row.target == str(pupil) and row.url == pupil.get_absolute_url() for row in rows)


def test_journal_filters_predecessor_outside_date_and_actor(client, admin_user, make_user):
    manager = make_user("journal-manager", Role.MANAGER)
    before = timezone.make_aware(datetime(2026, 10, 2, 23, 59))
    after = before + timedelta(minutes=2)
    branch = Branch(name="Before the change")
    branch._history_date = before
    branch.save_as(manager)
    branch.name = "After the change"
    branch._history_date = after
    branch.save_as(admin_user)
    branch.save_as(admin_user)  # no changes to a shown field

    kwargs = {
        "date_from": "2026-10-03",
        "date_to": "2026-10-03",
        "actor": admin_user.pk,
        "section": "catalog.branch",
        "action": Action.CHANGED,
    }
    with translation.override("en"):
        (row,) = records(journal(client, **kwargs))
        assert row.actor == admin_user
        assert row.changes[0].old == "Before the change"
        assert row.changes[0].new == "After the change"
        assert row.at == after
        response = journal(client, **kwargs)
        assert b"03.10.2026 00:01:00" in response.content
    assert records(journal(client, **(kwargs | {"actor": manager.pk}))) == []
    assert records(journal(client, **(kwargs | {"action": Action.CREATED}))) == []
    assert all(row.target != branch.name for row in records(journal(client)))


def test_journal_hides_secrets_and_tracks_file_fields(client, admin_user):
    pupil = student()
    contract = Contract.objects.create(student=pupil, number="AUD-1", scan="contracts/old.pdf")
    contract.scan = "contracts/new.pdf"
    contract.save_as(admin_user)
    admin_user.set_password("changed-password")
    admin_user.save()
    client.force_login(admin_user)
    response = journal(client, section="accounts.user")
    assert response.status_code == 200
    assert admin_user.password.encode() not in response.content
    assert all(
        change.label.lower() != "password" for row in records(response) for change in row.changes
    )
    changed = records(journal(client, section="contracts.contract", action=Action.CHANGED))
    assert any(change.new == "new.pdf" for change in changed[0].changes)


def test_journal_includes_staff_assignment_history(client, admin_user, make_user):
    employee = make_user("assigned-employee")
    branch = Branch.objects.create(name="Branch with a staff assignment")
    branch.staff.add(employee)
    branch.staff.remove(employee)
    rows = records(journal(client, section="catalog.branch", action=Action.CHANGED))
    assert len(rows) == 2
    assert rows[0].changes[0].old == rows[1].changes[0].new == str(employee)


def test_journal_query_count_and_pagination(client, admin_user):
    for index in range(3):
        student(f"Original {index}")
    with CaptureQueriesContext(connection) as small:
        assert journal(client, section="students.student").status_code == 200
    for index in range(30):
        student(f"Added {index}")
    with CaptureQueriesContext(connection) as large:
        first = journal(client, section="students.student")
    second = journal(client, section="students.student", page=2)
    assert len(small) == len(large)
    assert first.context["next_url"] and second.context["previous_url"]
    assert len(records(first)) == 25
    assert len(records(second)) == 8
    assert {r.target for r in records(first)}.isdisjoint(r.target for r in records(second))


def test_trash_filters_and_restores_multiple_sections(client, admin_user):
    branch = Branch.objects.create(name="Archived branch")
    pupil = student("Archived pupil")
    for obj in (branch, pupil):
        obj.archive(by=admin_user)
    url = reverse("audit:trash")
    assert records(client.get(url)) == [pupil, branch]
    assert records(client.get(url, {"section": "catalog.branch"})) == [branch]
    assert records(client.get(url, {"date_to": "2020-01-01"})) == []
    for obj in (branch, pupil):
        response = client.post(reverse("audit:restore", args=[obj._meta.label_lower, obj.pk]))
        assert response.url == url
        obj.refresh_from_db()
        assert not obj.is_archived
        assert obj.history.first().history_user == admin_user
    assert records(client.get(url)) == []


def test_trash_shows_conflict_and_leaves_row_archived(client, admin_user):
    branch = Branch.objects.create(name="Reused branch")
    branch.archive(by=admin_user)
    Branch.objects.create(name=branch.name)
    response = client.post(
        reverse("audit:restore", args=["catalog.branch", branch.pk]),
        follow=True,
        HTTP_ACCEPT_LANGUAGE="en",
    )
    assert response.status_code == 200
    assert b"cannot be restored" in response.content
    branch.refresh_from_db()
    assert branch.is_archived


def test_trash_uses_group_service_for_schedule_conflict(client, request):
    data = request.getfixturevalue("world")
    client.force_login(data["admin"])
    original = make_group(data)
    original.archive(by=data["admin"])
    make_group(data)
    response = client.post(
        reverse("audit:restore", args=["groups.group", original.pk]), follow=True
    )
    assert response.status_code == 200
    original.refresh_from_db()
    assert original.is_archived


def test_trash_restores_attendance_only_after_lesson_is_replanned(client, request):
    data = request.getfixturevalue("world")
    admin = data["admin"]
    client.force_login(admin)
    group = make_group(data)
    lesson = open_month(group, year=2026, month=9, by=admin)[0]
    enrollment = Enrollment.objects.create(
        group=group, student=student(), start_date=lesson.date, contract_number="AUD-ATT"
    )
    mark = Attendance.objects.create(
        lesson=lesson, enrollment=enrollment, status=AttendanceStatus.PRESENT
    )
    cancel_lesson(lesson, by=admin)
    url = reverse("audit:restore", args=["attendance.attendance", mark.pk])
    response = client.post(url, follow=True, HTTP_ACCEPT_LANGUAGE="en")
    assert b"Cannot mark attendance for a cancelled lesson." in response.content
    mark.refresh_from_db()
    assert mark.is_archived
    replan_lesson(lesson, by=admin)
    assert client.post(url).status_code == 302
    mark.refresh_from_db()
    assert not mark.is_archived and mark.status == AttendanceStatus.PRESENT


def test_trash_restores_lesson_and_recomputes_billability(client, request):
    data = request.getfixturevalue("world")
    admin = data["admin"]
    client.force_login(admin)
    group = make_group(data)
    lesson = open_month(group, year=2026, month=9, by=admin)[0]
    assert lesson.is_billable
    lesson.is_billable = False
    lesson.save_as(admin)
    lesson.archive(by=admin)
    url = reverse("audit:restore", args=["attendance.lesson", lesson.pk])
    assert client.post(url).status_code == 302
    lesson.refresh_from_db()
    assert not lesson.is_archived and lesson.is_billable
    assert (
        Lesson.objects.filter(
            group=group, billing_month=lesson.billing_month, is_billable=True
        ).count()
        == 12
    )


def test_trash_uses_payment_service_and_clears_reason(client, admin_user):
    payment = Payment.objects.create(
        student=student(),
        amount=10,
        paid_on=date.today(),
        method=PaymentMethod.CASH,
        received_by=admin_user,
        archive_reason="Duplicate payment",
    )
    payment.archive(by=admin_user)
    assert (
        client.post(reverse("audit:restore", args=["billing.payment", payment.pk])).status_code
        == 302
    )
    payment.refresh_from_db()
    assert not payment.is_archived and not payment.archive_reason


def test_audit_events_are_append_only(admin_user):
    event = AuditEvent.objects.create(kind=EventKind.VIEW, user=admin_user)
    event.target = "Rewritten"
    with pytest.raises(TypeError):
        event.save()
    with pytest.raises(TypeError):
        event.delete()
    with pytest.raises(TypeError):
        AuditEvent.objects.filter(pk=event.pk).update(target="Rewritten")
    with pytest.raises(TypeError):
        AuditEvent._base_manager.filter(pk=event.pk).delete()
    with pytest.raises(TypeError):
        AuditEvent.objects.bulk_update([event], ["target"])
    with pytest.raises(TypeError):
        AuditEvent.objects.bulk_create([event], update_conflicts=True, update_fields=["target"])
    event.refresh_from_db()
    assert event.target == ""


def sign_in(client, username, password, *, django_admin=False):
    name = "admin:login" if django_admin else "login"
    return client.post(reverse(name), {"username": username, "password": password})


def test_auth_events_and_authorized_card_views(client, make_user):
    manager = make_user("manager", Role.MANAGER)
    pupil = student()
    contract = Contract.objects.create(student=pupil, number="AUD-1")
    assert sign_in(client, manager.username, "bad password").status_code == 200
    assert sign_in(client, manager.username, PASSWORD).status_code == 302
    assert client.get(pupil.get_absolute_url()).status_code == 200
    assert client.get(contract.get_absolute_url()).status_code == 200
    assert client.head(contract.get_absolute_url()).status_code == 200
    assert client.get(reverse("contracts:contract_detail", args=[99999])).status_code == 404
    assert client.post(reverse("logout")).status_code == 302
    assert list(
        AuditEvent.objects.filter(user=manager).order_by("pk").values_list("kind", flat=True)
    ) == [EventKind.LOGIN_FAILED, EventKind.LOGIN, EventKind.VIEW, EventKind.VIEW, EventKind.LOGOUT]
    failed = AuditEvent.objects.get(kind=EventKind.LOGIN_FAILED)
    assert failed.username_tried == manager.username and failed.details == {}
    assert failed.ip == "127.0.0.1"


def test_login_lock_expires_across_both_login_forms(client, make_user, monkeypatch):
    user = make_user("root", Role.ADMIN, is_superuser=True, is_staff=True)
    now = timezone.now()
    monkeypatch.setattr("apps.audit.auth.timezone.now", lambda: now)
    neutral = "Неверный логин или пароль, либо вход временно заблокирован."
    for attempt in range(5):
        response = sign_in(client, user.username, "wrong", django_admin=bool(attempt % 2))
        assert response.status_code == 200
        assert neutral in response.content.decode()
    assert AuditEvent.objects.filter(kind=EventKind.LOCKED, user=user).count() == 1
    assert sign_in(client, user.username, PASSWORD).status_code == 200
    assert sign_in(client, user.username, PASSWORD, django_admin=True).status_code == 200
    now += timedelta(minutes=15)
    assert sign_in(client, user.username, PASSWORD, django_admin=True).status_code == 302


def test_rolling_window_success_and_admin_unlock(client, admin_user, make_user, monkeypatch):
    employee = make_user("employee")
    visitor = Client()
    now = timezone.now()
    monkeypatch.setattr("apps.audit.auth.timezone.now", lambda: now)
    for _ in range(4):
        sign_in(visitor, employee.username, "wrong")
    now += timedelta(minutes=16)
    sign_in(visitor, employee.username, "wrong")
    assert not AuditEvent.objects.filter(kind=EventKind.LOCKED).exists()
    assert sign_in(visitor, employee.username, PASSWORD).status_code == 302
    visitor.post(reverse("logout"))
    for _ in range(5):
        sign_in(visitor, employee.username, "wrong")
    locked = AuditEvent.objects.get(kind=EventKind.LOCKED)
    unlock_url = reverse("audit:unlock", args=[locked.pk])
    assert unlock_url.encode() in journal(client, action=EventKind.LOCKED).content
    assert client.get(unlock_url).status_code == 405
    assert client.post(unlock_url).status_code == 302
    assert sign_in(visitor, employee.username, PASSWORD).status_code == 302
    assert unlock_url.encode() not in journal(client, action=EventKind.LOCKED).content
    assert sign_in(Client(), "no-such-user", "incorrect").status_code == 200
    assert AuditEvent.objects.filter(username_tried="no-such-user", user__isnull=True).exists()


@pytest.mark.django_db(transaction=True)
def test_parallel_failures_lock_the_login_once(make_user):
    if connection.vendor != "postgresql":
        pytest.skip("Row-lock concurrency requires PostgreSQL.")
    user = make_user("parallel")
    start = Barrier(5)

    def attempt():
        try:
            start.wait(timeout=10)
            return authenticate(username=user.username, password="wrong")
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=5) as workers:
        results = [workers.submit(attempt) for _ in range(5)]
        assert all(result.result(timeout=15) is None for result in results)

    assert AuditEvent.objects.filter(user=user, kind=EventKind.LOGIN_FAILED).count() == 5
    assert AuditEvent.objects.filter(user=user, kind=EventKind.LOCKED).count() == 1
    assert authenticate(username=user.username, password=PASSWORD) is None


def workbook_rows(response):
    assert response.status_code == 200
    assert response.headers["Content-Disposition"].endswith('.xlsx"')
    book = load_workbook(BytesIO(b"".join(response.streaming_content)), read_only=True)
    try:
        return list(book.active.values)
    finally:
        book.close()


def test_export_uses_same_filtered_columns_and_all_pages(client, admin_user):
    for index in range(26):
        student(f"=Export item {index:02d}")
    student("Excluded")
    url = reverse("students:student_list")
    params = {"q": "Export item", "page": 2}
    screen = client.get(url, params)
    assert len(records(screen)) == 1
    export_url = screen.context["export_url"]
    assert "page=" not in export_url
    rows = workbook_rows(client.get(export_url))
    assert len(rows) == 27
    assert rows[0] == tuple(str(col.label) for col in screen.context["columns"])
    assert rows[-1][1] == "'" + records(screen)[0].full_name
    assert all(row[1].startswith("'=") for row in rows[1:])
    event = AuditEvent.objects.get(kind=EventKind.EXPORT, user=admin_user)
    assert event.details["section"] == "students.student"
    assert event.details["filters"] == {"q": "Export item"}
    assert event.details["filter_display"][0]["value"] == "Export item"
    assert event.details["row_count"] == 26


@pytest.mark.parametrize("prefix", ["=", "+", "-", "@"])
def test_payment_export_formula_escape_and_method_filter(client, admin_user, prefix):
    pupil = student()
    for method in (PaymentMethod.CASH, PaymentMethod.CARD):
        Payment.objects.create(
            student=pupil,
            amount=100,
            paid_on=date.today(),
            method=method,
            received_by=admin_user,
            comment=prefix + "1+1",
        )
    params = {"method": PaymentMethod.CASH}
    screen = client.get(reverse("billing:payment_list"), params)
    assert len(records(screen)) == 1
    rows = workbook_rows(client.get(screen.context["export_url"]))
    assert len(rows) == 2
    assert rows[1][-1] == "'" + prefix + "1+1"


@pytest.mark.parametrize("role", list(Role))
def test_audit_permissions_and_header(client, make_user, role):
    client.force_login(make_user("staff", role))
    allowed = role == Role.ADMIN
    expected = 200 if allowed else 403
    locked = AuditEvent.objects.create(kind=EventKind.LOCKED, username_tried="example")
    branch = Branch.objects.create(name="Archived")
    branch.archive(by=make_user("by-archive"))
    for name in ("audit:journal", "audit:trash"):
        assert client.get(reverse(name)).status_code == expected
    assert client.post(reverse("audit:unlock", args=[locked.pk])).status_code == (
        302 if allowed else 403
    )
    assert client.post(
        reverse("audit:restore", args=["catalog.branch", branch.pk])
    ).status_code == (302 if allowed else 403)
    home = client.get(reverse("dashboard:home"))
    assert (reverse("audit:journal").encode() in home.content) is allowed

    for list_name, export_name in EXPORTS:
        screen = client.get(reverse(list_name))
        assert (reverse(export_name).encode() in screen.content) is allowed
        response = client.get(reverse(export_name))
        assert response.status_code == expected
        if allowed:
            assert len(workbook_rows(response)) == 1


def test_invalid_filters_are_form_errors(client, admin_user):
    with translation.override("en"):
        response = journal(client, date_from="2026-12-01", date_to="2026-11-01")
    assert response.status_code == 200
    assert response.context["filter_form"].errors["date_to"]
    assert client.post(reverse("audit:restore", args=["auth.permission", 1])).status_code == 404


def test_audit_filters_and_trash_headers_render_in_russian(client, admin_user):
    branch = Branch.objects.create(name="Test branch")
    branch.archive(by=admin_user)
    journal_html = journal(client).content.decode()
    assert "Сотрудник" in journal_html and "Staff member" not in journal_html
    trash_html = client.get(reverse("audit:trash")).content.decode()
    assert "В архиве с" in trash_html and "Кто отправил в архив" in trash_html


def test_journal_details_definition_list_disclosure_and_single_line_record(client, admin_user):
    pupil = Student(last_name="Longsurname", first_name="Student")
    pupil.save_as(admin_user)
    pupil.first_name = "Changed"
    pupil.middle_name = "Middle"
    pupil.last_name = "Renamed"
    pupil.school = "School 42"
    pupil.save_as(admin_user)
    with translation.override("en"):
        response = journal(client, section="students.student")
    assert response.status_code == 200
    content = response.content.decode()
    assert '<dl class="journal-details">' in content
    assert "<dt>" in content and "<dd>" in content
    assert '<details class="activity-details' in content
    assert "<summary>" in content
    assert f'<a href="{pupil.get_absolute_url()}" class="link whitespace-nowrap">' in content
