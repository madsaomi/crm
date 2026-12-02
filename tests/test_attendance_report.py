from datetime import date
from io import BytesIO

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from apps.accounts.roles import Role
from apps.attendance.links import sheet_url
from apps.attendance.models import Attendance, AttendanceStatus, Lesson, LessonStatus
from apps.attendance.reports import attendance_report
from apps.audit.models import AuditEvent, EventKind
from apps.groups.models import Enrollment, EnrollmentStatus, Group
from apps.students.models import Student
from apps.ui.navigation import STUDY, header_links_for
from tests import test_groups
from tests.test_groups import make_group

world = test_groups.world

pytestmark = pytest.mark.django_db
SEPTEMBER = date(2026, 9, 1)
OCTOBER = date(2026, 10, 1)
MONTH = {"month": "2026-09"}


def enrollment(group, name, *, start=SEPTEMBER, student=None, **fields):
    return Enrollment.objects.create(
        group=group,
        student=student or Student.objects.create(first_name="Student", last_name=name),
        start_date=start,
        contract_number=name,
        **fields,
    )


def lesson(group, day, **fields):
    return Lesson.objects.create(
        group=group,
        date=day,
        start_time=group.start_time,
        billing_month=day.replace(day=1),
        **fields,
    )


def mark(session, entry, status):
    return Attendance.objects.create(lesson=session, enrollment=entry, status=status)


def screen(client, **params):
    return client.get(reverse("attendance:report"), {**MONTH, **params}, HTTP_ACCEPT_LANGUAGE="en")


def group_rows(response):
    return [row["object"] for row in response.context["group_rows"]]


def test_marks_rosters_and_departures_are_aggregated_by_scope(world):
    first = make_group(world)
    second = make_group(world, room=world["room2"], start_time=first.end_time)
    staying = enrollment(first, "Staying")
    leaving = enrollment(
        first,
        "Leaving",
        status=EnrollmentStatus.LEFT,
        end_date=date(2026, 9, 30),
        left_reason="Moved away",
    )
    transferring = enrollment(
        first,
        "Transfer",
        status=EnrollmentStatus.TRANSFERRED,
        end_date=date(2026, 9, 15),
    )
    moved = enrollment(
        second,
        "Transfer",
        student=transferring.student,
        start=date(2026, 9, 16),
        transferred_from=transferring,
    )
    day = lesson(first, date(2026, 9, 2))
    mark(day, staying, AttendanceStatus.PRESENT)
    mark(day, leaving, AttendanceStatus.ABSENT)
    mark(day, transferring, AttendanceStatus.EXCUSED)
    cancelled = lesson(first, date(2026, 9, 4), status=LessonStatus.CANCELLED)
    rescheduled = lesson(
        first,
        date(2026, 9, 7),
        status=LessonStatus.RESCHEDULED,
        rescheduled_to_date=date(2026, 9, 8),
    )
    mark(cancelled, staying, AttendanceStatus.PRESENT)
    mark(rescheduled, staying, AttendanceStatus.PRESENT)
    lesson(first, date(2026, 9, 9))
    mark(lesson(second, date(2026, 9, 18)), moved, AttendanceStatus.PRESENT)
    mark(lesson(first, OCTOBER), staying, AttendanceStatus.PRESENT)

    result = attendance_report(SEPTEMBER, Group.objects.all())

    first_row, second_row = result.groups
    assert first_row.group == first and second_row.group == second
    assert (first_row.students_start, first_row.students_end, first_row.left) == (3, 2, 1)
    assert (second_row.students_start, second_row.students_end, second_row.left) == (0, 1, 0)
    assert first_row.marks.percent == pytest.approx(100 / 3)
    assert first_row.marks.low
    assert first_row.marks.lessons == 1
    assert second_row.marks.percent == 100
    assert not second_row.marks.low
    assert (result.marks.percent, result.marks.missed, result.marks.excused) == (50, 2, 1)
    assert result.marks.lessons == 2
    assert result.left == 1
    assert result.departures == [leaving]
    (teacher,) = result.teachers
    assert (teacher.groups, teacher.students, teacher.left) == (2, 3, 1)
    assert teacher.marks.percent == 50


def test_report_filters_apply_to_every_panel_and_preserve_month_links(client, world):
    first = make_group(world)
    second = make_group(
        world,
        room=world["uni_room"],
        teacher=world["bekzod"],
        direction=world["ielts"],
        level=world["band5"],
    )
    entry = enrollment(
        first,
        "First",
        status=EnrollmentStatus.LEFT,
        end_date=date(2026, 9, 20),
        left_reason="Changed plans",
    )
    later = enrollment(second, "Other")
    mark(lesson(first, SEPTEMBER), entry, AttendanceStatus.ABSENT)
    mark(lesson(second, SEPTEMBER), later, AttendanceStatus.PRESENT)
    mark(lesson(second, OCTOBER), later, AttendanceStatus.EXCUSED)
    client.force_login(world["manager"])

    for params in (
        {"branch": world["univer"].pk},
        {"teacher": world["bekzod"].pk},
        {"direction": world["ielts"].pk},
    ):
        response = screen(client, **params)
        assert [row.group for row in group_rows(response)] == [second]
        assert response.context["summary"][0][1] == 100
        assert response.context["summary"][3][1] == 0
        assert len(response.context["teacher_rows"]) == 1
        assert response.context["departure_rows"] == []
        assert sheet_url(second.pk, SEPTEMBER) in response.content.decode()
        for name, value in params.items():
            assert f"{name}={value}" in response.context["next_month_url"]

    response = screen(client, month="2026-10")
    assert [row.group for row in group_rows(response)] == [second]
    assert response.context["summary"][2][1] == 1
    assert sheet_url(second.pk, OCTOBER) in response.content.decode()

    combined = screen(client, teacher=world["bekzod"].pk, branch=world["saraev"].pk)
    assert group_rows(combined) == []


def test_report_sorts_group_percent_numerically_and_shows_departure_link(client, world):
    first = make_group(world)
    second = make_group(world, room=world["room2"], teacher=world["bekzod"])
    no_marks = make_group(world, room=world["uni_room"], start_time=first.end_time)
    enrollment(no_marks, "No marks")
    leaving = enrollment(
        first,
        "Leaving",
        status=EnrollmentStatus.LEFT,
        end_date=date(2026, 9, 3),
        left_reason="Moved away",
    )
    staying = enrollment(second, "Staying")
    mark(lesson(first, SEPTEMBER), leaving, AttendanceStatus.ABSENT)
    mark(lesson(second, SEPTEMBER), staying, AttendanceStatus.PRESENT)
    client.force_login(world["manager"])

    for sort, expected in (("5", [first, second, no_marks]), ("-5", [second, first, no_marks])):
        response = screen(client, sort=sort)
        assert [row.group for row in group_rows(response)] == expected
        html = response.content.decode()
        assert leaving.student.get_absolute_url() in html
        assert "03.09.2026" in html and "Moved away" in html
        assert "badge-alert" in html and "Below 70%" in html
        assert ("descending" if sort.startswith("-") else "ascending") in html


@pytest.mark.parametrize("role", list(Role))
def test_report_permissions_and_menu(client, make_user, role):
    user = make_user("staff", role)
    client.force_login(user)
    menu_groups = [
        link.group for link in header_links_for(user) if link.url_name == "attendance:report"
    ]
    allowed = role in (Role.ADMIN, Role.MANAGER)
    assert menu_groups == ([STUDY] if allowed else [])
    response = screen(client)
    assert response.status_code == (200 if allowed else 403)
    export_url = reverse("attendance:report_export")
    assert client.get(export_url, MONTH).status_code == (200 if role == Role.ADMIN else 403)
    if response.status_code == 200:
        html = response.content.decode()
        assert f'href="{reverse("attendance:report")}"' in html
        assert (export_url in html) == (role == Role.ADMIN)


def test_empty_report_and_current_month(client, make_user):
    client.force_login(make_user("manager", Role.MANAGER))
    response = client.get(reverse("attendance:report"), HTTP_ACCEPT_LANGUAGE="ru")
    assert response.context["month"] == timezone.localdate().replace(day=1)
    assert "нет данных о посещаемости и зачислениях" in response.content.decode()
    assert response.context["summary"][0][1] is None
    assert group_rows(response) == []


def test_excel_exports_filtered_report_and_records_audit_event(client, world):
    included = make_group(world)
    excluded = make_group(world, room=world["uni_room"], teacher=world["bekzod"])
    leaving = enrollment(
        included,
        "Leaving",
        status=EnrollmentStatus.LEFT,
        end_date=date(2026, 9, 4),
        left_reason="=Not an Excel formula",
    )
    enrollment(excluded, "Excluded")
    mark(lesson(included, SEPTEMBER), leaving, AttendanceStatus.EXCUSED)
    client.force_login(world["admin"])
    branch = str(world["saraev"].pk)
    response = screen(client, branch=branch)
    workbook_response = client.get(response.context["export_url"], HTTP_ACCEPT_LANGUAGE="en")
    assert workbook_response.status_code == 200
    book = load_workbook(BytesIO(b"".join(workbook_response.streaming_content)), read_only=True)
    try:
        assert book.sheetnames == ["Summary", "By group", "By teacher", "Departures"]
        assert list(book["Summary"].values)[1] == ("2026-09", 0, 1, 1, 1)
        assert [row[0] for row in list(book["By group"].values)[1:]] == [included.name]
        assert len(list(book["By teacher"].values)) == 2
        assert list(book["Departures"].values)[1][-1] == "'=Not an Excel formula"
    finally:
        book.close()
    event = AuditEvent.objects.get(kind=EventKind.EXPORT, user=world["admin"])
    assert event.details["section"] == "attendance.report"
    assert event.details["filters"] == {"month": "2026-09", "branch": branch}
    assert event.details["row_count"] == 4


def test_report_query_count_is_constant_for_thirty_groups(client, world):
    first = make_group(world)
    client.force_login(world["admin"])

    def add_data(group, index):
        entry = enrollment(
            group,
            f"Student-{index}",
            status=EnrollmentStatus.LEFT,
            end_date=date(2026, 9, 30),
            left_reason="Moved away",
        )
        mark(lesson(group, SEPTEMBER), entry, AttendanceStatus.PRESENT)

    add_data(first, 0)
    with CaptureQueriesContext(connection) as one:
        assert len(group_rows(screen(client))) == 1
    for index in range(1, 30):
        group = Group.objects.create(
            teacher=first.teacher,
            direction=first.direction,
            level=first.level,
            room=first.room,
            start_date=first.start_date,
            start_time=first.start_time,
            weekdays=first.weekdays,
            monthly_price=first.monthly_price,
            capacity=first.capacity,
        )
        add_data(group, index)
    with CaptureQueriesContext(connection) as thirty:
        assert len(group_rows(screen(client))) == 30
    assert len(thirty) == len(one)
