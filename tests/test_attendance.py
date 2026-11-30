"""Lessons and attendance (apps.attendance): generation, marking, permissions, regions."""

import datetime

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from apps.accounts.roles import Role
from apps.attendance import services
from apps.attendance.models import Attendance, AttendanceStatus, Lesson, LessonStatus
from apps.catalog.models import Branch, Direction, Level, Room
from apps.groups.models import Group
from apps.groups.services import enroll, save_group
from apps.groups.weekdays import MWF
from apps.students.models import Student

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(make_user):
    branch = Branch.objects.create(name="Сараев")
    direction = Direction.objects.create(name="Kids English")
    level = Level.objects.create(direction=direction, name="Kids 5-6")
    room = Room.objects.create(branch=branch, name="101", capacity=12)
    teacher = make_user("aysulu", Role.TEACHER, first_name="Aysulu")
    other_teacher = make_user("bekzod", Role.TEACHER, first_name="Bekzod")
    manager = make_user("mgr", Role.MANAGER, first_name="Dilnoza")
    supporter = make_user("sup", Role.SUPPORTER, first_name="Malika")
    admin = make_user("boss", Role.ADMIN)
    group = Group(
        direction=direction,
        level=level,
        teacher=teacher,
        room=room,
        weekdays=MWF,
        start_time=datetime.time(9, 0),
        duration_minutes=90,
        start_date=datetime.date(2026, 9, 1),
        end_date=datetime.date(2026, 12, 31),
        capacity=12,
        monthly_price=690_000,
    )
    group = save_group(group, by=manager)
    student = Student.objects.create(last_name="Иванов", first_name="Тимур")
    enrollment = enroll(
        student,
        group,
        contract_number="LS5-101",
        start_date=datetime.date(2026, 9, 2),
        by=manager,
    )
    return {
        "branch": branch,
        "direction": direction,
        "level": level,
        "room": room,
        "teacher": teacher,
        "other_teacher": other_teacher,
        "manager": manager,
        "supporter": supporter,
        "admin": admin,
        "group": group,
        "student": student,
        "enrollment": enrollment,
    }


def test_open_month_generates_scheduled_lessons_and_is_idempotent(world):
    # September 2026 MWF: 2, 4, 7, 9, 11, 14, 16, 18, 21, 23, 25, 28, 30 -> 13 dates
    created = services.open_month(world["group"], year=2026, month=9, by=world["manager"])
    assert len(created) == 13
    assert sum(1 for lesson in created if lesson.is_billable) == 12
    assert created[-1].is_billable is False
    assert all(lesson.billing_month == datetime.date(2026, 9, 1) for lesson in created)

    # Re-opening the same month creates nothing new
    again = services.open_month(world["group"], year=2026, month=9, by=world["manager"])
    assert again == []
    assert Lesson.objects.filter(group=world["group"]).count() == 13


def test_open_month_respects_course_dates_and_refuses_empty_month(world):
    with pytest.raises(ValidationError):
        services.open_month(world["group"], year=2026, month=8, by=world["manager"])


def test_cancel_reschedule_and_restore_lesson(world):
    lessons = services.open_month(world["group"], year=2026, month=10, by=world["manager"])
    lesson = lessons[0]

    cancelled = services.cancel_lesson(lesson, by=world["manager"])
    assert cancelled.status == LessonStatus.CANCELLED
    with pytest.raises(ValidationError):
        services.mark_attendance(
            cancelled, world["enrollment"], status=AttendanceStatus.PRESENT, by=world["manager"]
        )

    restored = services.restore_lesson_planned(cancelled, by=world["manager"])
    assert restored.status == LessonStatus.PLANNED

    new_date = lesson.date + datetime.timedelta(days=1)
    moved = services.reschedule_lesson(
        restored, to_date=new_date, to_time=datetime.time(11, 0), by=world["manager"]
    )
    assert moved.status == LessonStatus.RESCHEDULED
    assert moved.effective_date == new_date
    assert moved.effective_time == datetime.time(11, 0)


def test_mark_and_clear_attendance_and_group_mismatch(world):
    lessons = services.open_month(world["group"], year=2026, month=10, by=world["manager"])
    lesson = lessons[0]

    mark = services.mark_attendance(
        lesson, world["enrollment"], status=AttendanceStatus.PRESENT, by=world["teacher"]
    )
    assert mark.status == AttendanceStatus.PRESENT

    updated = services.mark_attendance(
        lesson, world["enrollment"], status=AttendanceStatus.EXCUSED, by=world["teacher"]
    )
    assert updated.pk == mark.pk
    assert updated.status == AttendanceStatus.EXCUSED

    assert services.clear_attendance(lesson, world["enrollment"], by=world["teacher"]) is True
    assert Attendance.objects.filter(lesson=lesson, enrollment=world["enrollment"]).count() == 0

    other_group = Group(
        direction=world["direction"],
        level=world["level"],
        teacher=world["other_teacher"],
        room=world["room"],
        weekdays=MWF,
        start_time=datetime.time(14, 0),
        duration_minutes=90,
        start_date=datetime.date(2026, 9, 1),
        capacity=12,
        monthly_price=690_000,
    )
    other_group = save_group(other_group, by=world["manager"])
    other_lessons = services.open_month(other_group, year=2026, month=10, by=world["manager"])
    with pytest.raises(ValidationError):
        services.mark_attendance(
            other_lessons[0],
            world["enrollment"],
            status=AttendanceStatus.PRESENT,
            by=world["manager"],
        )


def test_permissions_across_roles(client, world):
    lessons = services.open_month(world["group"], year=2026, month=10, by=world["manager"])
    lesson = lessons[0]
    sheet_url = f"{reverse('attendance:group_attendance', args=[world['group'].pk])}?month=2026-10"
    open_url = reverse("attendance:open_month", args=[world["group"].pk])
    mark_url = reverse("attendance:mark_attendance", args=[world["group"].pk])
    cancel_url = reverse("attendance:lesson_cancel", args=[lesson.pk])
    reschedule_url = reverse("attendance:lesson_reschedule", args=[lesson.pk])

    # Anonymous -> login redirect
    assert client.get(sheet_url).status_code == 302
    assert client.get(reschedule_url).status_code == 302

    # Other teacher -> 404 (not in visible_groups)
    client.force_login(world["other_teacher"])
    assert client.get(sheet_url).status_code == 404
    assert client.post(open_url, {"month": "2026-11"}).status_code == 403

    # Own teacher -> can view and mark, cannot open month or cancel
    client.force_login(world["teacher"])
    assert client.get(sheet_url).status_code == 200
    assert client.post(open_url, {"month": "2026-11"}).status_code == 403
    assert client.post(cancel_url).status_code == 403
    resp = client.post(
        mark_url,
        {
            "lesson_id": lesson.pk,
            "enrollment_id": world["enrollment"].pk,
            "status": AttendanceStatus.PRESENT,
            "month": "2026-10",
        },
        HTTP_HX_REQUEST="true",
    )
    assert resp.status_code == 200
    assert Attendance.objects.filter(
        lesson=lesson, enrollment=world["enrollment"], status=AttendanceStatus.PRESENT
    ).exists()

    # Toggling same status clears it
    resp = client.post(
        mark_url,
        {
            "lesson_id": lesson.pk,
            "enrollment_id": world["enrollment"].pk,
            "status": AttendanceStatus.PRESENT,
            "month": "2026-10",
        },
        HTTP_HX_REQUEST="true",
    )
    assert resp.status_code == 200
    assert not Attendance.objects.filter(lesson=lesson, enrollment=world["enrollment"]).exists()

    # Supporter -> can view, cannot mark or manage
    client.force_login(world["supporter"])
    assert client.get(sheet_url).status_code == 200
    assert (
        client.post(
            mark_url,
            {
                "lesson_id": lesson.pk,
                "enrollment_id": world["enrollment"].pk,
                "status": AttendanceStatus.ABSENT,
            },
        ).status_code
        == 403
    )

    # Manager -> can open month, cancel, reschedule, restore
    client.force_login(world["manager"])
    assert client.post(open_url, {"month": "2026-11"}).status_code == 302
    assert Lesson.objects.filter(group=world["group"], date__month=11).count() > 0
    assert client.post(cancel_url).status_code == 302
    lesson.refresh_from_db()
    assert lesson.status == LessonStatus.CANCELLED


def test_card_regions_and_query_count(client, world, django_assert_num_queries):
    lessons = services.open_month(world["group"], year=2026, month=10, by=world["manager"])
    services.mark_attendance(
        lessons[0], world["enrollment"], status=AttendanceStatus.ABSENT, by=world["manager"]
    )
    client.force_login(world["manager"])

    group_resp = client.get(world["group"].get_absolute_url())
    assert group_resp.status_code == 200
    assert "group-attendance" in group_resp.content.decode()

    student_resp = client.get(world["student"].get_absolute_url())
    assert student_resp.status_code == 200
    assert "student-attendance" in student_resp.content.decode()

    sheet_url = f"{reverse('attendance:group_attendance', args=[world['group'].pk])}?month=2026-10"
    with django_assert_num_queries(7) as captured:
        resp = client.get(sheet_url)
        assert resp.status_code == 200
    assert len(captured) == 7
