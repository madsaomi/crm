"""Lessons and attendance (apps.attendance): billing rule, models, services,
access by role, endpoints, leaks, card regions and query counts.

Review tags: S6-OOD-NN, S6-CA-NN, S6-API-NN (plans/reviews/06-review-1.md).
"""

import datetime

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.accounts.roles import Role
from apps.attendance import services
from apps.attendance.billing import BILLABLE_LESSONS_PER_MONTH, assign_billability
from apps.attendance.card_regions import group_attendance_region, student_attendance_region
from apps.attendance.models import Attendance, AttendanceStatus, Lesson, LessonStatus
from apps.catalog.models import Branch, Direction, Level, Room
from apps.core.money import format_sum
from apps.core.versions import record_version
from apps.groups.models import Group, RoomBooking
from apps.groups.services import enroll, leave, save_group
from apps.groups.weekdays import MWF, TTS
from apps.students.models import Contact, ContactKind, Student
from apps.students.phones import format_phone

D = datetime.date
T = datetime.time
# September 2026, Mon/Wed/Fri: 13 class days.
COURSE_START = D(2026, 9, 1)
COURSE_END = D(2026, 12, 31)
SEPTEMBER = [D(2026, 9, d) for d in (2, 4, 7, 9, 11, 14, 16, 18, 21, 23, 25, 28, 30)]

URLS = {
    "sheet": "attendance:group_attendance",
    "open_month": "attendance:group_attendance_open_month",
    "mark": "attendance:group_attendance_mark",
    "mark_rest_present": "attendance:lesson_mark_rest_present",
    "cancel": "attendance:lesson_cancel",
    "reschedule": "attendance:lesson_reschedule",
    "replan": "attendance:lesson_replan",
}

PRICE = 690_000
CONTRACT = "LS5-101"
PHONE = "+998901234567"


def url(name: str, pk: int) -> str:
    return reverse(URLS[name], args=[pk])


def sheet(group, month: str = "2026-09") -> str:
    return f"{url('sheet', group.pk)}?month={month}"


# --- fixtures -------------------------------------------------------------------


@pytest.fixture
def world(make_user):
    branch = Branch.objects.create(name="Сараев")
    direction = Direction.objects.create(name="Kids English")
    level = Level.objects.create(direction=direction, name="Kids 5-6")
    room = Room.objects.create(branch=branch, name="101", capacity=12)
    other_room = Room.objects.create(branch=branch, name="102", capacity=12)
    teacher = make_user("aysulu", Role.TEACHER, first_name="Aysulu")
    other_teacher = make_user("bekzod", Role.TEACHER, first_name="Bekzod")
    manager = make_user("mgr", Role.MANAGER, first_name="Dilnoza")
    supporter = make_user("sup", Role.SUPPORTER, first_name="Malika")
    admin = make_user("boss", Role.ADMIN)

    def make_group(*, teacher=teacher, room=room, start=COURSE_START, end=COURSE_END):
        group = Group(
            direction=direction,
            level=level,
            teacher=teacher,
            room=room,
            weekdays=MWF,
            start_time=T(9, 0),
            duration_minutes=90,
            start_date=start,
            end_date=end,
            capacity=12,
            monthly_price=PRICE,
        )
        return save_group(group, by=manager)

    group = make_group()
    student = Student.objects.create(last_name="Иванов", first_name="Тимур")
    Contact.objects.create(student=student, phone=PHONE, kind=ContactKind.OWN)
    enrollment = enroll(
        student, group, contract_number=CONTRACT, start_date=D(2026, 9, 2), by=manager
    )
    return {
        "room": room,
        "other_room": other_room,
        "teacher": teacher,
        "other_teacher": other_teacher,
        "manager": manager,
        "supporter": supporter,
        "admin": admin,
        "group": group,
        "make_group": make_group,
        "student": student,
        "enrollment": enrollment,
    }


@pytest.fixture
def september(world):
    return services.open_month(world["group"], year=2026, month=9, by=world["manager"])


def billable_dates(group, month=COURSE_START):
    return [
        lesson.date
        for lesson in Lesson.objects.filter(group=group, billing_month=month, is_billable=True)
    ]


def test_open_month_keeps_a_day_occupied_by_a_rescheduled_lesson(world, september):
    group, manager = world["group"], world["manager"]
    day = D(2026, 10, 2)
    moved = services.reschedule_lesson(september[-1], rescheduled_to_date=day, by=manager).lesson

    services.open_month(group, year=2026, month=10, by=manager)

    assert list(
        Lesson.objects.filter(group=group).with_effective_date().filter(effective_on=day)
    ) == [moved]
    assert services.open_month(group, year=2026, month=10, by=manager) == []


def post_mark(client, group, lesson, enrollment, status, *, htmx=True):
    extra = {"HTTP_HX_REQUEST": "true"} if htmx else {}
    data = {"lesson": lesson.pk, "enrollment": enrollment.pk, "status": status}
    return client.post(url("mark", group.pk), data, **extra)


# --- the billing rule, without a database (S6-OOD-01, S6-CA-04, S6-API-06) ---------


def _lessons(dates):
    return [
        Lesson(pk=i + 1, date=day, start_time=T(9, 0), status=LessonStatus.PLANNED)
        for i, day in enumerate(dates)
    ]


def test_assign_billability_marks_the_first_12_by_date():
    lessons = _lessons(SEPTEMBER)
    changed = assign_billability(reversed(lessons))
    assert [lesson.is_billable for lesson in lessons] == [True] * 12 + [False]
    assert changed == [lessons[-1]]  # the default is billable; only the 13th changed
    assert BILLABLE_LESSONS_PER_MONTH == 12


def test_assign_billability_cancelled_lesson_frees_a_place():
    lessons = _lessons(SEPTEMBER)
    lessons[2].status = LessonStatus.CANCELLED
    assign_billability(lessons)
    assert lessons[2].is_billable is False
    assert lessons[12].is_billable is True  # Q-05


def test_assign_billability_ranks_rescheduled_lesson_by_its_new_day():
    lessons = _lessons(SEPTEMBER)
    lessons[0].status = LessonStatus.RESCHEDULED
    lessons[0].rescheduled_to_date = D(2026, 10, 1)
    assign_billability(lessons)
    assert lessons[0].is_billable is False
    assert lessons[12].is_billable is True


def test_assign_billability_never_bills_archived_lessons():
    lessons = _lessons(SEPTEMBER[:3])
    lessons[1].archived_at = datetime.datetime(2026, 9, 1, tzinfo=datetime.UTC)
    assign_billability(lessons)
    assert [lesson.is_billable for lesson in lessons] == [True, False, True]


# --- open_month -------------------------------------------------------------------


def test_open_month_creates_every_class_day_and_bills_12(world, september):
    assert [lesson.date for lesson in september] == SEPTEMBER
    assert billable_dates(world["group"]) == SEPTEMBER[:12]
    assert all(lesson.billing_month == D(2026, 9, 1) for lesson in september)
    assert services.open_month(world["group"], year=2026, month=9, by=world["manager"]) == []
    assert Lesson.objects.filter(group=world["group"]).count() == 13


def test_open_month_partial_reopen_keeps_billing_by_date(world, september):
    # S6-OOD-01: a lesson re-created on reopening takes its place by date.
    september[0].archive(by=world["manager"])
    services.open_month(world["group"], year=2026, month=9, by=world["manager"])
    assert billable_dates(world["group"]) == SEPTEMBER[:12]
    assert not Lesson.objects.get(group=world["group"], date=SEPTEMBER[12]).is_billable


def test_open_month_course_starting_and_ending_mid_month(world):
    group = world["make_group"](
        teacher=world["other_teacher"],
        room=world["other_room"],
        start=D(2026, 9, 15),
        end=D(2026, 12, 11),
    )
    sept = services.open_month(group, year=2026, month=9, by=world["manager"])
    assert sept[0].date == D(2026, 9, 16)
    dec = services.open_month(group, year=2026, month=12, by=world["manager"])
    assert dec[-1].date == D(2026, 12, 11)


def test_open_month_refuses_empty_month_and_archived_group(world):
    with pytest.raises(ValidationError):
        services.open_month(world["group"], year=2026, month=8, by=world["manager"])
    world["group"].archive(by=world["manager"])
    with pytest.raises(ValidationError) as error:
        services.open_month(world["group"], year=2026, month=9, by=world["manager"])
    assert "group" in error.value.message_dict


# --- lesson status changes and billability ---------------------------------------


def test_cancelling_the_third_lesson_bills_the_thirteenth(world, september):
    services.cancel_lesson(september[2], by=world["manager"])
    assert billable_dates(world["group"]) == SEPTEMBER[:2] + SEPTEMBER[3:]
    services.replan_lesson(september[2], by=world["manager"])
    assert billable_dates(world["group"]) == SEPTEMBER[:12]


def test_rescheduling_across_the_month_boundary(world, september):
    moved = services.reschedule_lesson(
        september[0], rescheduled_to_date=D(2026, 10, 1), by=world["manager"]
    ).lesson
    assert moved.billing_month == D(2026, 9, 1)  # stays in its billing month (Q-05)
    assert billable_dates(world["group"]) == SEPTEMBER[1:]
    october = Lesson.objects.filter(group=world["group"]).for_month(2026, 10)
    assert list(october) == [moved]
    assert moved not in Lesson.objects.filter(group=world["group"]).for_month(2026, 9)


def test_transitions_refuse_what_the_map_does_not_allow(world, september):
    # S6-OOD-11
    services.cancel_lesson(september[0], by=world["manager"])
    with pytest.raises(ValidationError):
        services.cancel_lesson(september[0], by=world["manager"])
    with pytest.raises(ValidationError):
        services.replan_lesson(september[1], by=world["manager"])
    with pytest.raises(ValidationError):
        services.reschedule_lesson(
            september[0], rescheduled_to_date=D(2026, 9, 3), by=world["manager"]
        )


def test_cancel_archives_marks_and_replan_does_not_bring_them_back(world, september):
    # S6-OOD-04, S6-CA-02
    lesson = september[0]
    services.set_attendance(
        lesson, world["enrollment"], status=AttendanceStatus.PRESENT, by=world["teacher"]
    )
    services.cancel_lesson(lesson, by=world["manager"])
    assert not Attendance.objects.filter(lesson=lesson).exists()
    assert Attendance.all_objects.filter(lesson=lesson).archived().count() == 1
    services.replan_lesson(lesson, by=world["manager"])
    assert not Attendance.objects.filter(lesson=lesson).exists()


def test_status_changes_refuse_an_archived_group(world, september):
    world["group"].archive(by=world["manager"])
    with pytest.raises(ValidationError):
        services.cancel_lesson(september[0], by=world["manager"])


# --- models -------------------------------------------------------------------------


def test_lesson_unique_per_group_and_date_among_not_archived(world, september):
    duplicate = Lesson(
        group=world["group"], date=SEPTEMBER[0], start_time=T(9, 0), billing_month=D(2026, 9, 1)
    )
    with pytest.raises(ValidationError):
        duplicate.full_clean()
    september[0].archive(by=world["manager"])
    duplicate.full_clean()


def test_attendance_unique_and_remarkable_after_archive(world, september):
    lesson, enrollment = september[0], world["enrollment"]
    first = services.set_attendance(
        lesson, enrollment, status=AttendanceStatus.PRESENT, by=world["teacher"]
    )
    with pytest.raises(ValidationError):
        Attendance(
            lesson=lesson, enrollment=enrollment, status=AttendanceStatus.ABSENT
        ).full_clean()
    services.set_attendance(lesson, enrollment, status=None, by=world["teacher"])
    again = services.set_attendance(
        lesson, enrollment, status=AttendanceStatus.ABSENT, by=world["teacher"]
    )
    assert again.pk != first.pk
    assert Attendance.all_objects.filter(lesson=lesson, enrollment=enrollment).count() == 2


def test_attendance_clean_refuses_another_groups_lesson(world):
    other = world["make_group"](teacher=world["other_teacher"], room=world["other_room"])
    other_lesson = services.open_month(other, year=2026, month=9, by=world["manager"])[0]
    mark = Attendance(
        lesson=other_lesson, enrollment=world["enrollment"], status=AttendanceStatus.PRESENT
    )
    with pytest.raises(ValidationError) as error:
        mark.full_clean()
    assert "enrollment" in error.value.message_dict
    with pytest.raises(ValidationError):
        services.set_attendance(
            other_lesson, world["enrollment"], status=AttendanceStatus.PRESENT, by=world["admin"]
        )


def test_lesson_clean_reschedule_rules(world, september):
    lesson = september[0]
    lesson.status = LessonStatus.RESCHEDULED
    with pytest.raises(ValidationError) as error:
        lesson.full_clean()
    assert "rescheduled_to_date" in error.value.message_dict
    lesson.rescheduled_to_date = lesson.date
    lesson.rescheduled_to_time = lesson.start_time
    with pytest.raises(ValidationError):
        lesson.full_clean()
    lesson.rescheduled_to_time = T(11, 0)
    lesson.full_clean()  # same day, another time
    lesson.status = LessonStatus.PLANNED
    lesson.full_clean()
    assert lesson.rescheduled_to_date is None and lesson.rescheduled_to_time is None


# --- set_attendance -----------------------------------------------------------------


def test_set_attendance_is_idempotent_and_writes_history(world, september):
    lesson, enrollment, by = september[0], world["enrollment"], world["teacher"]
    mark = services.set_attendance(lesson, enrollment, status=AttendanceStatus.PRESENT, by=by)
    services.set_attendance(lesson, enrollment, status=AttendanceStatus.PRESENT, by=by)
    assert mark.history.count() == 1
    services.set_attendance(lesson, enrollment, status=AttendanceStatus.EXCUSED, by=by)
    services.set_attendance(lesson, enrollment, status=None, by=by)
    history = list(Attendance.history.filter(id=mark.pk).order_by("history_date"))
    assert [row.status for row in history] == ["present", "excused", "excused"]
    assert history[-1].archived_at is not None
    assert all(row.history_user == by for row in history)


def test_set_attendance_refuses_cancelled_lesson_and_archived_group(world, september):
    services.cancel_lesson(september[0], by=world["manager"])
    with pytest.raises(ValidationError):
        services.set_attendance(
            september[0], world["enrollment"], status=AttendanceStatus.PRESENT, by=world["admin"]
        )
    world["group"].archive(by=world["manager"])
    with pytest.raises(ValidationError):
        services.set_attendance(
            september[1], world["enrollment"], status=AttendanceStatus.PRESENT, by=world["admin"]
        )


def test_set_attendance_only_within_enrollment_dates(world, september):
    # ASSUMPTION(Q-07): before the first lesson and after the last day: refused.
    late = enroll(
        Student.objects.create(last_name="Петров", first_name="Али"),
        world["group"],
        contract_number="LS5-102",
        start_date=D(2026, 9, 14),
        by=world["manager"],
    )
    with pytest.raises(ValidationError) as error:
        services.set_attendance(
            september[0], late, status=AttendanceStatus.PRESENT, by=world["manager"]
        )
    assert "enrollment" in error.value.message_dict
    leave(world["enrollment"], end_date=D(2026, 9, 9), left_reason="moved", by=world["manager"])
    gone = world["enrollment"]
    gone.refresh_from_db()
    services.set_attendance(september[3], gone, status=AttendanceStatus.PRESENT, by=world["admin"])
    with pytest.raises(ValidationError):
        services.set_attendance(
            september[4], gone, status=AttendanceStatus.PRESENT, by=world["admin"]
        )


# --- access by role (S6-OOD-07, S6-API-01, S6-API-08) ---------------------------------

ROLES = ("admin", "manager", "supporter", "teacher", "other_teacher", "anon")

# action -> expected status per role, in the order of ROLES
MATRIX = {
    "sheet": (200, 200, 200, 200, 404, 302),
    "mark": (200, 200, 403, 200, 404, 302),
    "mark_rest_present": (302, 302, 403, 302, 403, 302),
    "open_month": (302, 302, 403, 403, 404, 302),
    "cancel": (302, 302, 403, 403, 404, 302),
    "reschedule_get": (200, 200, 403, 403, 404, 302),
    "reschedule_post": (302, 302, 403, 403, 404, 302),
    "replan": (302, 302, 403, 403, 404, 302),
}


def _request(client, world, september, action):
    group, lesson = world["group"], september[0]
    if action == "sheet":
        return client.get(sheet(group))
    if action == "mark":
        return post_mark(client, group, lesson, world["enrollment"], "present")
    if action == "mark_rest_present":
        return client.post(url(action, lesson.pk))
    if action == "open_month":
        return client.post(url("open_month", group.pk), {"billing_month": "2026-10"})
    if action == "cancel":
        return client.post(url("cancel", lesson.pk))
    if action == "reschedule_get":
        return client.get(url("reschedule", lesson.pk))
    if action == "reschedule_post":
        return client.post(
            url("reschedule", lesson.pk),
            {"rescheduled_to_date": "2026-09-03", "record_version": record_version(lesson)},
        )
    if action == "replan":
        cancelled = september[1]
        services.cancel_lesson(cancelled, by=world["manager"])
        return client.post(url("replan", cancelled.pk))
    raise AssertionError(action)


@pytest.mark.parametrize("action", MATRIX)
@pytest.mark.parametrize("role", ROLES)
def test_role_matrix(client, world, september, role, action):
    if role != "anon":
        client.force_login(world[role])
    response = _request(client, world, september, action)
    assert response.status_code == MATRIX[action][ROLES.index(role)]
    if action == "mark_rest_present":
        assert Attendance.objects.filter(lesson=september[0]).exists() == (
            role in {"admin", "manager", "teacher"}
        )
    if role == "anon":
        assert reverse("login") in response["Location"]


def test_archived_group_sheet_is_read_only(client, world, september):
    # S6-OOD-09
    services.set_attendance(
        september[0], world["enrollment"], status=AttendanceStatus.PRESENT, by=world["admin"]
    )
    world["group"].archive(by=world["manager"])
    client.force_login(world["manager"])
    response = client.get(sheet(world["group"]))
    html = response.content.decode()
    assert response.status_code == 200
    assert "mark-trigger" not in html
    assert url("open_month", world["group"].pk) not in html
    assert url("cancel", september[1].pk) not in html
    assert url("mark_rest_present", september[1].pk) not in html
    assert "mark-present" in html
    assert (
        post_mark(client, world["group"], september[1], world["enrollment"], "present").status_code
        == 403
    )
    assert client.post(url("mark_rest_present", september[1].pk)).status_code == 403


# --- endpoints (S6-API-03, S6-API-04, S6-API-07, S6-API-15) ----------------------------


def test_post_only_routes_refuse_get(client, world, september):
    client.force_login(world["manager"])
    for name, pk in (
        ("open_month", world["group"].pk),
        ("mark", world["group"].pk),
        ("mark_rest_present", september[0].pk),
        ("cancel", september[0].pk),
        ("replan", september[0].pk),
    ):
        assert client.get(url(name, pk)).status_code == 405, name


def _add_attendance_enrollment(world, name, *, start=SEPTEMBER[0]):
    return enroll(
        Student.objects.create(last_name=name, first_name="Али"),
        world["group"],
        contract_number=f"LS5-{name}",
        start_date=start,
        by=world["manager"],
    )


def test_mark_rest_present_fills_only_markable_empty_cells(client, world, september, monkeypatch):
    group, lesson = world["group"], september[0]
    manager, teacher = world["manager"], world["teacher"]
    services.reschedule_lesson(lesson, rescheduled_to_date=D(2026, 9, 3), by=manager)
    ended = world["enrollment"]
    leave(ended, end_date=D(2026, 9, 2), left_reason="moved", by=manager)
    _add_attendance_enrollment(world, "Late", start=D(2026, 9, 4))
    archived = _add_attendance_enrollment(world, "Archived")
    archived.archive(by=manager)
    already_marked = {
        status: services.set_attendance(
            lesson, _add_attendance_enrollment(world, status.value), status=status, by=manager
        )
        for status in AttendanceStatus
    }
    starts_on_lesson = _add_attendance_enrollment(world, "First", start=D(2026, 9, 3))
    ends_on_lesson = _add_attendance_enrollment(world, "Last")
    leave(ends_on_lesson, end_date=D(2026, 9, 3), left_reason="moved", by=manager)
    notifications = []
    monkeypatch.setattr(
        services, "attendance_changed", lambda group_id, *, by: notifications.append((group_id, by))
    )
    action = url("mark_rest_present", lesson.pk)
    client.force_login(teacher)
    response = client.get(sheet(group))
    assert f'<form method="post" action="{action}">' in response.content.decode()
    assert "Отметить остальных: был" in response.content.decode()

    next_url = f"{sheet(group)}&source=lesson-menu"
    response = client.post(action, {"next": next_url}, follow=True)
    assert response.redirect_chain == [(next_url, 302)]
    assert [(message.level_tag, str(message)) for message in response.context["messages"]] == [
        ("success", "Отмечено «был»: 2")
    ]
    assert "Отмечено «был»: 2" in response.content.decode()
    expected = {mark.enrollment_id: status for status, mark in already_marked.items()}
    for enrollment in (starts_on_lesson, ends_on_lesson):
        expected[enrollment.pk] = AttendanceStatus.PRESENT
    marks = dict(Attendance.objects.filter(lesson=lesson).values_list("enrollment_id", "status"))
    assert marks == expected
    for enrollment in (starts_on_lesson, ends_on_lesson):
        mark = Attendance.objects.get(lesson=lesson, enrollment=enrollment)
        history = mark.history.get()
        assert history.history_type == "+"
        assert history.status == AttendanceStatus.PRESENT
        assert history.history_user == teacher
    assert all(mark.history.count() == 1 for mark in already_marked.values())
    assert action not in response.content.decode()

    response = client.post(action, {"next": "https://example.com/"}, follow=True)
    assert response.redirect_chain == [(sheet(group), 302)]
    assert [(message.level_tag, str(message)) for message in response.context["messages"]] == [
        ("info", "Нет ячеек, которые осталось отметить.")
    ]
    assert "Нет ячеек, которые осталось отметить." in response.content.decode()
    assert Attendance.history.filter(lesson=lesson).count() == len(expected)
    assert notifications == [(group.pk, teacher)]


def test_mark_rest_present_hidden_from_support_and_on_cancelled_lessons(client, world, september):
    group, lesson = world["group"], september[0]
    action = url("mark_rest_present", lesson.pk)
    client.force_login(world["supporter"])
    assert action not in client.get(sheet(group)).content.decode()
    services.cancel_lesson(lesson, by=world["manager"])
    client.force_login(world["manager"])
    response = client.get(sheet(group))
    assert action not in response.content.decode()
    assert url("mark_rest_present", september[1].pk) in response.content.decode()

    response = client.post(action, follow=True, headers={"Accept-Language": "en"})
    assert response.redirect_chain == [(sheet(group), 302)]
    assert [(message.level_tag, str(message)) for message in response.context["messages"]] == [
        ("error", "Cannot mark attendance for a cancelled lesson.")
    ]
    assert not Attendance.history.filter(lesson=lesson).exists()


def test_mark_rest_present_rolls_back_marks_and_history_on_failure(world, september, monkeypatch):
    lesson = september[0]
    failing = _add_attendance_enrollment(world, "Failing")
    save_as = Attendance.save_as

    def fail_on_second_mark(mark, by):
        if mark.enrollment_id == failing.pk:
            raise ValidationError("Cannot save the second mark.")
        save_as(mark, by)

    monkeypatch.setattr(Attendance, "save_as", fail_on_second_mark)
    with pytest.raises(ValidationError, match="Cannot save the second mark"):
        services.mark_rest_present(lesson, by=world["manager"])
    assert not Attendance.objects.filter(lesson=lesson).exists()
    assert not Attendance.history.filter(lesson=lesson).exists()


def test_mark_endpoint_set_clear_and_plain_post(client, world, september):
    client.force_login(world["teacher"])
    group, lesson, enrollment = world["group"], september[0], world["enrollment"]
    response = post_mark(client, group, lesson, enrollment, "absent")
    assert response.status_code == 200
    assert "mark-absent" in response.content.decode()
    assert Attendance.objects.get(lesson=lesson, enrollment=enrollment).status == "absent"
    response = post_mark(client, group, lesson, enrollment, "absent")  # idempotent
    assert Attendance.objects.get(lesson=lesson, enrollment=enrollment).status == "absent"
    assert post_mark(client, group, lesson, enrollment, "clear").status_code == 200
    assert not Attendance.objects.filter(lesson=lesson, enrollment=enrollment).exists()
    response = post_mark(client, group, lesson, enrollment, "present", htmx=False)
    assert response.status_code == 302
    assert response["Location"] == sheet(group)


def test_mark_endpoint_refusals(client, world, september):
    client.force_login(world["manager"])
    group, enrollment = world["group"], world["enrollment"]
    # S6-OOD-16, S6-API-16: a refusal is a 200 with the cell and its message,
    # so htmx swaps it without any global rule for 4xx.
    response = post_mark(client, group, september[0], enrollment, "maybe")
    html = response.content.decode()
    assert response.status_code == 200
    assert f'id="cell-{enrollment.pk}-{september[0].pk}"' in html
    assert 'role="alert"' in html
    assert not Attendance.objects.filter(lesson=september[0]).exists()
    # A cancelled lesson: refused by the service, also shown in the cell.
    services.cancel_lesson(september[1], by=world["manager"])
    response = post_mark(client, group, september[1], enrollment, "present")
    html = response.content.decode()
    assert response.status_code == 200
    assert 'role="alert"' in html
    assert "cell-off" in html
    # A lesson of another group: 404.
    other = world["make_group"](teacher=world["other_teacher"], room=world["other_room"])
    other_lesson = services.open_month(other, year=2026, month=9, by=world["manager"])[0]
    assert post_mark(client, group, other_lesson, enrollment, "present").status_code == 404
    # Ids that are not numbers: 400, not 500.
    response = client.post(
        url("mark", group.pk),
        {"lesson": "abc", "enrollment": "1; drop", "status": "present"},
        HTTP_HX_REQUEST="true",
    )
    assert response.status_code == 400
    assert response["HX-Reswap"] == "none"  # the row is left as it was


def test_open_month_form_refuses_a_bad_month(client, world):
    client.force_login(world["manager"])
    response = client.post(url("open_month", world["group"].pk), {"billing_month": "2026-13"})
    assert response.status_code == 302
    assert not Lesson.objects.filter(group=world["group"]).exists()
    response = client.post(url("open_month", world["group"].pk), {"billing_month": "2026-09"})
    assert response["Location"] == sheet(world["group"])
    assert Lesson.objects.filter(group=world["group"]).count() == 13
    assert client.get(f"{url('sheet', world['group'].pk)}?month=nope").status_code == 400


@pytest.mark.parametrize("month", ["0001-01", "1999-12", "2101-01", "9999-12"])
def test_months_outside_the_crm_years_are_form_errors(client, world, month):
    # S6-API-18: not a 500 from the month arithmetic.
    client.force_login(world["manager"])
    assert client.get(f"{url('sheet', world['group'].pk)}?month={month}").status_code == 400
    response = client.post(url("open_month", world["group"].pk), {"billing_month": month})
    assert response.status_code == 302
    assert not Lesson.objects.filter(group=world["group"]).exists()


def test_reschedule_form_errors_land_on_model_fields(client, world, september):
    client.force_login(world["manager"])
    lesson = september[0]
    response = client.post(
        url("reschedule", lesson.pk),
        {
            "rescheduled_to_date": lesson.date.isoformat(),
            "rescheduled_to_time": "09:00",
            "record_version": record_version(lesson),
        },
    )
    assert response.status_code == 200
    assert "rescheduled_to_date" in response.context["form"].errors


# --- leaks: teachers see no contract, price or phone (S6-API-14) ------------------------


def test_teacher_pages_do_not_leak_money_contracts_or_phones(client, world, september):
    services.set_attendance(
        september[0], world["enrollment"], status=AttendanceStatus.PRESENT, by=world["admin"]
    )
    client.force_login(world["teacher"])
    pages = [
        client.get(sheet(world["group"])),
        post_mark(client, world["group"], september[1], world["enrollment"], "absent"),
        client.get(world["group"].get_absolute_url()),
        client.get(world["student"].get_absolute_url()),
    ]
    for response in pages:
        assert response.status_code == 200
        html = response.content.decode()
        for secret in (CONTRACT, format_sum(PRICE), PHONE, format_phone(PHONE)):
            assert secret not in html, secret
    # «Extra» lessons and the billing fields are money.
    assert "Доп." not in pages[0].content.decode()
    region = group_attendance_region(world["group"], world["teacher"])
    assert region.withheld_fields[Lesson] >= {"is_billable", "billing_month"}


def test_manager_sees_the_secrets_the_teacher_does_not(client, world):
    # Positive control for the leak test: each string is one the pages render.
    client.force_login(world["manager"])
    group_html = client.get(world["group"].get_absolute_url()).content.decode()
    assert CONTRACT in group_html
    assert format_sum(PRICE) in group_html
    student_html = client.get(world["student"].get_absolute_url()).content.decode()
    assert PHONE in student_html or format_phone(PHONE) in student_html


def test_cells_are_grey_only_outside_dates_or_when_cancelled(client, world, september):
    late = enroll(
        Student.objects.create(last_name="Петров", first_name="Али"),
        world["group"],
        contract_number="LS5-102",
        start_date=D(2026, 9, 14),
        by=world["manager"],
    )
    services.cancel_lesson(september[6], by=world["manager"])
    client.force_login(world["supporter"])  # reads only: no menus, still not grey
    response = client.get(sheet(world["group"]))
    cells = {
        (cell["enrollment"].pk, cell["lesson"].pk): cell
        for row in response.context["rows"]
        for cell in row["cells"]
    }
    enrollment = world["enrollment"]
    assert not cells[(enrollment.pk, september[0].pk)]["off"]
    assert cells[(enrollment.pk, september[6].pk)]["off"]
    assert cells[(late.pk, september[0].pk)]["off"]
    assert not cells[(late.pk, september[7].pk)]["off"]
    html = response.content.decode()
    assert f'id="cell-{enrollment.pk}-{september[0].pk}" class="px-1 text-center' in html
    assert "mark-trigger" not in html
    assert html.count("cell-off") == len(lessons_off := [c for c in cells.values() if c["off"]])
    assert lessons_off


def test_student_card_history_keeps_removed_marks(world, september):
    lesson, by = september[0], world["teacher"]
    services.set_attendance(lesson, world["enrollment"], status=AttendanceStatus.PRESENT, by=by)
    services.set_attendance(lesson, world["enrollment"], status=None, by=by)
    region = student_attendance_region(world["student"], world["manager"])
    assert region.context["marks"] == []
    assert len(region.history_records) == 1


def test_manager_sees_extra_lessons(client, world, september):
    client.force_login(world["manager"])
    assert "Доп." in client.get(sheet(world["group"])).content.decode()


# --- card regions ---------------------------------------------------------------------


def test_student_region_shows_only_the_teachers_own_groups(world, september):
    other = world["make_group"](teacher=world["other_teacher"], room=world["other_room"])
    other_lesson = services.open_month(other, year=2026, month=9, by=world["manager"])[0]
    elsewhere = enroll(
        world["student"],
        other,
        contract_number=CONTRACT,
        start_date=D(2026, 9, 2),
        by=world["manager"],
    )
    services.set_attendance(
        other_lesson, elsewhere, status=AttendanceStatus.ABSENT, by=world["admin"]
    )
    services.set_attendance(
        september[0], world["enrollment"], status=AttendanceStatus.PRESENT, by=world["admin"]
    )
    teacher_marks = student_attendance_region(world["student"], world["teacher"]).context["marks"]
    assert {mark.lesson.group_id for mark in teacher_marks} == {world["group"].pk}
    manager_marks = student_attendance_region(world["student"], world["manager"]).context["marks"]
    assert len(manager_marks) == 2


def test_group_region_hidden_from_another_teacher_and_open_month_from_readers(world):
    assert group_attendance_region(world["group"], world["other_teacher"]) is None
    for role in ("teacher", "supporter"):
        assert (
            group_attendance_region(world["group"], world[role]).context["open_month_url"] is None
        )
    assert group_attendance_region(world["group"], world["manager"]).context["open_month_url"]


def test_open_month_button_hidden_on_the_sheet_from_teacher_and_supporter(client, world):
    open_url = url("open_month", world["group"].pk)
    for role, shown in (("teacher", False), ("supporter", False), ("manager", True)):
        client.force_login(world[role])
        assert (open_url in client.get(sheet(world["group"])).content.decode()) is shown, role


def test_regions_render_on_cards(client, world, september):
    client.force_login(world["manager"])
    assert "group-attendance" in client.get(world["group"].get_absolute_url()).content.decode()
    assert "student-attendance" in client.get(world["student"].get_absolute_url()).content.decode()


# --- query count (S6-API-15) ------------------------------------------------------------


def _sheet_queries(client, group) -> int:
    with CaptureQueriesContext(connection) as captured:
        assert client.get(sheet(group)).status_code == 200
    return len(captured)


def test_sheet_query_count_does_not_grow_with_students_and_lessons(client, world):
    small = world["make_group"](teacher=world["other_teacher"], room=world["other_room"])
    services.open_month(small, year=2026, month=9, by=world["manager"])
    Lesson.objects.filter(group=small).exclude(date=SEPTEMBER[0]).update(
        archived_at=datetime.datetime(2026, 9, 1, tzinfo=datetime.UTC)
    )
    small_enrollment = enroll(
        Student.objects.create(last_name="А", first_name="Б"),
        small,
        contract_number="LS5-201",
        start_date=D(2026, 9, 2),
        by=world["manager"],
    )
    # A mark on each sheet too, so the one «Worked off» note query (Q-21) runs
    # for both and the comparison stays apples-to-apples.
    services.set_attendance(
        Lesson.objects.get(group=small, date=SEPTEMBER[0]),
        small_enrollment,
        status="present",
        by=world["manager"],
    )
    services.open_month(world["group"], year=2026, month=9, by=world["manager"])
    for i in range(3):
        enrollment = enroll(
            Student.objects.create(last_name=f"Ученик{i}", first_name="Х"),
            world["group"],
            contract_number=f"LS5-30{i}",
            start_date=D(2026, 9, 2),
            by=world["manager"],
        )
        lesson = Lesson.objects.filter(group=world["group"]).first()
        services.set_attendance(lesson, enrollment, status="present", by=world["manager"])
    client.force_login(world["manager"])
    one_by_one = _sheet_queries(client, small)
    many = _sheet_queries(client, world["group"])
    assert one_by_one == many


# --- review round 2 -----------------------------------------------------------------


def test_menu_items_always_send_their_own_value(client, world, september):
    # S6-OOD-17, S6-API-17: the checked mark posts «present», never «clear».
    services.set_attendance(
        september[0], world["enrollment"], status=AttendanceStatus.PRESENT, by=world["admin"]
    )
    client.force_login(world["manager"])
    html = client.get(sheet(world["group"])).content.decode()
    assert '"status": "present"}' in html
    # one «clear» on the sheet: the «Clear» item of the one marked cell
    assert html.count('"status": "clear"') == 1


def test_stale_page_posts_its_own_value(client, world, september):
    # S6-OOD-26: the manager's page shows «present» (checked); meanwhile the
    # teacher sets «absent». The stale page's «present» item posts «present»
    # (never «clear»), so the mark exists and is «present» — what was clicked.
    lesson, enrollment = september[0], world["enrollment"]
    services.set_attendance(lesson, enrollment, status=AttendanceStatus.PRESENT, by=world["admin"])
    client.force_login(world["manager"])
    stale = client.get(sheet(world["group"])).content.decode()
    assert '"status": "present"}' in stale
    services.set_attendance(lesson, enrollment, status=AttendanceStatus.ABSENT, by=world["teacher"])
    post_mark(client, world["group"], lesson, enrollment, "present")
    assert Attendance.objects.get(lesson=lesson, enrollment=enrollment).status == "present"


def test_mark_left_after_a_backdated_leave_offers_only_clear(client, world, september):
    # ASSUMPTION(Q-11): the mark stays; the cell is grey with «Clear» only.
    lesson, enrollment = september[3], world["enrollment"]  # 09.09
    services.set_attendance(lesson, enrollment, status=AttendanceStatus.ABSENT, by=world["admin"])
    leave(enrollment, end_date=D(2026, 9, 7), left_reason="moved", by=world["manager"])
    assert Attendance.objects.filter(lesson=lesson, enrollment=enrollment).exists()
    # the supporter reads only: the letter, no menu
    client.force_login(world["supporter"])
    html = client.get(sheet(world["group"])).content.decode()
    assert "mark-absent" in html
    assert "mark-trigger" not in html
    client.force_login(world["teacher"])
    html = client.get(sheet(world["group"])).content.decode()
    cell = html[html.index(f'id="cell-{enrollment.pk}-{lesson.pk}"') :]
    cell = cell[: cell.index("</td>")]
    assert "cell-off" in cell
    assert 'role="menuitemradio"' not in cell
    assert '"status": "clear"' in cell
    response = post_mark(client, world["group"], lesson, enrollment, "clear")
    assert response.status_code == 200
    assert not Attendance.objects.filter(lesson=lesson, enrollment=enrollment).exists()
    # S6-OOD-27: the cell has no menu any more, so it takes the focus itself.
    assert 'tabindex="-1"' in response.content.decode()


@pytest.fixture
def late(world):
    return enroll(
        Student.objects.create(last_name="Петров", first_name="Али"),
        world["group"],
        contract_number="LS5-102",
        start_date=D(2026, 9, 14),
        by=world["manager"],
    )


def test_reschedule_archives_marks_the_new_day_does_not_cover(world, september, late):
    lesson = september[6]  # 16.09
    services.set_attendance(lesson, late, status=AttendanceStatus.PRESENT, by=world["admin"])
    services.set_attendance(
        lesson, world["enrollment"], status=AttendanceStatus.PRESENT, by=world["admin"]
    )
    change = services.reschedule_lesson(
        lesson, rescheduled_to_date=D(2026, 9, 12), by=world["manager"]
    )
    assert change.removed_marks == 1
    assert not Attendance.objects.filter(lesson=lesson, enrollment=late).exists()
    assert Attendance.objects.filter(lesson=lesson, enrollment=world["enrollment"]).exists()


def test_replan_archives_marks_the_planned_day_does_not_cover(world, september, late):
    lesson = september[2]  # 07.09, before the late student's first lesson
    services.reschedule_lesson(lesson, rescheduled_to_date=D(2026, 9, 15), by=world["manager"])
    services.set_attendance(lesson, late, status=AttendanceStatus.PRESENT, by=world["admin"])
    assert services.replan_lesson(lesson, by=world["manager"]).removed_marks == 1
    assert not Attendance.objects.filter(lesson=lesson, enrollment=late).exists()


def test_lesson_str_and_sheet_order_use_the_actual_day_and_time(world, september):
    # S6-API-19, S6-OOD-21
    moved = services.reschedule_lesson(
        september[2],
        rescheduled_to_date=D(2026, 9, 3),
        rescheduled_to_time=T(8, 0),
        by=world["manager"],
    ).lesson
    assert str(moved) == "03.09.2026 08:00"
    order = list(Lesson.objects.filter(group=world["group"]).for_month(2026, 9))
    assert order[:3] == [september[0], moved, september[1]]
    assert [lesson.is_billable for lesson in order] == [True] * 12 + [False]


def test_column_menu_button_names_the_actual_date(client, world, september):
    services.reschedule_lesson(september[0], rescheduled_to_date=D(2026, 9, 3), by=world["manager"])
    client.force_login(world["manager"])
    html = client.get(sheet(world["group"])).content.decode()
    assert "Действия с занятием 03.09" in html
    assert 'aria-labelledby="lesson-' in html


# --- review round 3 -----------------------------------------------------------------


def test_backdated_leave_into_last_month_keeps_the_row_with_clear(client, world):
    # S6-CA-14, ASSUMPTION(Q-11): the leave ends in September, a mark stands in
    # October: the October sheet still shows the student, grey, with «Clear».
    october = services.open_month(world["group"], year=2026, month=10, by=world["manager"])
    enrollment = world["enrollment"]
    services.set_attendance(
        october[1], enrollment, status=AttendanceStatus.ABSENT, by=world["admin"]
    )
    leave(enrollment, end_date=D(2026, 9, 30), left_reason="moved", by=world["manager"])
    client.force_login(world["teacher"])
    html = client.get(sheet(world["group"], "2026-10")).content.decode()
    cell = html[html.index(f'id="cell-{enrollment.pk}-{october[1].pk}"') :]
    cell = cell[: cell.index("</td>")]
    assert "cell-off" in cell and '"status": "clear"' in cell
    assert 'role="menuitemradio"' not in cell
    # a student without marks that month is not a row
    assert (
        f'id="cell-{enrollment.pk}-'
        not in client.get(sheet(world["group"], "2026-11")).content.decode()
    )
    assert post_mark(client, world["group"], october[1], enrollment, "clear").status_code == 200
    assert not Attendance.objects.filter(lesson=october[1], enrollment=enrollment).exists()


def test_archived_enrollment_with_marks_stays_visible_and_clearable(client, world, september):
    enrollment = world["enrollment"]
    services.set_attendance(
        september[0], enrollment, status=AttendanceStatus.PRESENT, by=world["admin"]
    )
    enrollment.archive(by=world["admin"])
    client.force_login(world["manager"])
    html = client.get(sheet(world["group"])).content.decode()
    assert f'id="cell-{enrollment.pk}-{september[0].pk}"' in html
    assert post_mark(client, world["group"], september[0], enrollment, "clear").status_code == 200
    assert not Attendance.objects.filter(lesson=september[0], enrollment=enrollment).exists()


def test_a_mark_cannot_be_set_on_an_archived_enrollment_through_the_endpoint(
    client, world, september
):
    # S6-OOD-28 / S6-CA-20: the endpoint resolves archived enrollments (to clear
    # their marks) but must still refuse to set one.
    enrollment = world["enrollment"]
    services.set_attendance(
        september[0], enrollment, status=AttendanceStatus.PRESENT, by=world["admin"]
    )
    enrollment.archive(by=world["admin"])
    client.force_login(world["manager"])

    response = post_mark(client, world["group"], september[0], enrollment, "absent")

    assert response.status_code == 200
    assert 'role="alert"' in response.content.decode()
    mark = Attendance.objects.get(lesson=september[0], enrollment=enrollment)
    assert mark.status == AttendanceStatus.PRESENT


def test_a_mark_cannot_be_set_on_an_archived_enrollment_through_the_service(world, september):
    # S6-OOD-28 / S6-CA-20
    enrollment = world["enrollment"]
    enrollment.archive(by=world["admin"])

    with pytest.raises(ValidationError):
        services.set_attendance(
            september[0], enrollment, status=AttendanceStatus.PRESENT, by=world["admin"]
        )

    assert not Attendance.all_objects.filter(lesson=september[0], enrollment=enrollment).exists()


def test_reschedule_refuses_another_lesson_day_and_days_outside_the_course(world, september):
    # S6-CA-06
    with pytest.raises(ValidationError) as error:
        services.reschedule_lesson(
            september[0], rescheduled_to_date=SEPTEMBER[1], by=world["admin"]
        )
    assert "rescheduled_to_date" in error.value.message_dict
    with pytest.raises(ValidationError) as error:
        services.reschedule_lesson(
            september[0], rescheduled_to_date=D(2027, 1, 4), by=world["admin"]
        )
    assert "rescheduled_to_date" in error.value.message_dict
    # a cancelled lesson's day is free
    services.cancel_lesson(september[1], by=world["admin"])
    services.reschedule_lesson(september[0], rescheduled_to_date=SEPTEMBER[1], by=world["admin"])


def test_replan_refuses_a_day_another_lesson_moved_onto(world, september):
    services.reschedule_lesson(september[0], rescheduled_to_date=D(2026, 9, 3), by=world["admin"])
    services.reschedule_lesson(september[1], rescheduled_to_date=SEPTEMBER[0], by=world["admin"])
    with pytest.raises(ValidationError):
        services.replan_lesson(september[0], by=world["admin"])


def test_reschedule_out_of_the_crm_years_is_a_form_error(client, world, september):
    # S6-API-24: the bound is the domain's (months.py), checked by form and model.
    lesson = september[0]
    lesson.status = LessonStatus.RESCHEDULED
    lesson.rescheduled_to_date = D(2101, 1, 3)
    with pytest.raises(ValidationError) as error:
        lesson.full_clean()
    assert "2100" in error.value.message_dict["rescheduled_to_date"][0]
    client.force_login(world["manager"])
    response = client.post(
        url("reschedule", september[1].pk), {"rescheduled_to_date": "2101-01-03"}
    )
    assert response.status_code == 200
    assert "rescheduled_to_date" in response.context["form"].errors


def test_billing_month_is_required(world):
    # S6-API-06
    lesson = Lesson(group=world["group"], date=D(2026, 9, 2), start_time=T(9, 0))
    with pytest.raises(ValidationError) as error:
        lesson.full_clean()
    assert "billing_month" in error.value.message_dict


def test_lesson_changes_report_removed_marks(client, world, september, late):
    # S6-API-25: «Marks removed: N» after a move that removed some.
    lesson = september[6]
    services.set_attendance(lesson, late, status=AttendanceStatus.PRESENT, by=world["admin"])
    client.force_login(world["manager"])
    response = client.post(
        url("reschedule", lesson.pk),
        {"rescheduled_to_date": "2026-09-12", "record_version": record_version(lesson)},
        follow=True,
    )
    texts = [str(message) for message in response.context["messages"]]
    assert any("Снято отметок: 1" in text for text in texts), texts
    assert any("12.09.2026" in text for text in texts), texts


def test_cancel_message_names_the_actual_day(client, world, september):
    # S6-API-28
    services.reschedule_lesson(september[0], rescheduled_to_date=D(2026, 9, 3), by=world["admin"])
    client.force_login(world["manager"])
    response = client.post(url("cancel", september[0].pk), follow=True)
    texts = [str(message) for message in response.context["messages"]]
    assert any("03.09.2026" in text for text in texts), texts
    response = client.get(url("reschedule", september[1].pk))
    assert "04.09.2026" in response.context["page_title"]


def test_month_form_shows_its_real_error(client, world):
    # S6-API-27
    client.force_login(world["manager"])
    response = client.post(
        url("open_month", world["group"].pk), {"billing_month": "2101-01"}, follow=True
    )
    texts = [str(message) for message in response.context["messages"]]
    assert any("2100" in text for text in texts), texts
    response = client.get(f"{url('sheet', world['group'].pk)}?month=2101-01")
    assert "2100" in response.content.decode()


def test_no_arrow_past_the_first_or_last_month(client, world):
    # S6-API-32
    client.force_login(world["manager"])
    first = client.get(sheet(world["group"], "2000-01")).content.decode()
    assert "month=1999-12" not in first and "month=2000-02" in first
    last = client.get(sheet(world["group"], "2100-12")).content.decode()
    assert "month=2101-01" not in last and "month=2100-11" in last


def test_moving_into_a_booked_room_is_refused(client, world):
    # Q-12: moving onto a busy room is refused at the date field, not a warning.
    group = world["make_group"](teacher=world["other_teacher"], room=world["other_room"], end=None)
    march = services.open_month(group, year=2030, month=3, by=world["manager"])
    RoomBooking.objects.create(
        room=world["other_room"],
        date=D(2030, 3, 5),
        start_time=T(9, 0),
        end_time=T(10, 0),
        reason="Экзамен",
        created_by=world["manager"],
    )
    client.force_login(world["manager"])
    response = client.post(
        url("reschedule", march[1].pk),
        {"rescheduled_to_date": "2030-03-05", "record_version": record_version(march[1])},
    )
    assert response.status_code == 200
    assert "Экзамен" in response.content.decode()
    assert Lesson.objects.get(pk=march[1].pk).status == LessonStatus.PLANNED


def _clash_group(world, *, teacher, room, weekdays, start_time, end=None):
    """A group for the Q-12 move tests, away from the main group's room and
    teacher unless a clash is wanted, with an open-ended course for 2030."""
    return save_group(
        Group(
            direction=world["group"].direction,
            level=world["group"].level,
            teacher=teacher,
            room=room,
            weekdays=weekdays,
            start_time=start_time,
            duration_minutes=90,
            start_date=D(2030, 1, 1),
            end_date=end,
            capacity=12,
            monthly_price=PRICE,
        ),
        by=world["manager"],
    )


def test_moving_onto_another_group_in_the_room_is_refused(world):
    # Q-12: another group of the same room at the new time blocks the move.
    moving = _clash_group(
        world, teacher=world["teacher"], room=world["room"], weekdays=MWF, start_time=T(9, 0)
    )
    services.open_month(moving, year=2030, month=3, by=world["manager"])
    other = _clash_group(
        world, teacher=world["other_teacher"], room=world["room"], weekdays=TTS, start_time=T(14, 0)
    )
    services.open_month(other, year=2030, month=3, by=world["manager"])
    lessons = Lesson.objects.filter(group=moving, billing_month=D(2030, 3, 1))
    with pytest.raises(ValidationError) as error:
        services.reschedule_lesson(
            lessons[1],
            rescheduled_to_date=D(2030, 3, 5),
            rescheduled_to_time=T(14, 0),
            by=world["manager"],
        )
    assert "rescheduled_to_date" in error.value.message_dict


def test_moving_onto_the_teachers_other_group_is_refused(world):
    # Q-12: the teacher leading another group in another room blocks the move.
    moving = _clash_group(
        world, teacher=world["teacher"], room=world["room"], weekdays=MWF, start_time=T(9, 0)
    )
    services.open_month(moving, year=2030, month=3, by=world["manager"])
    other = _clash_group(
        world, teacher=world["teacher"], room=world["other_room"], weekdays=TTS, start_time=T(14, 0)
    )
    services.open_month(other, year=2030, month=3, by=world["manager"])
    lessons = Lesson.objects.filter(group=moving, billing_month=D(2030, 3, 1))
    with pytest.raises(ValidationError) as error:
        services.reschedule_lesson(
            lessons[1],
            rescheduled_to_date=D(2030, 3, 5),
            rescheduled_to_time=T(14, 0),
            by=world["manager"],
        )
    assert "rescheduled_to_date" in error.value.message_dict


def test_moving_onto_another_groups_moved_lesson_is_refused(world):
    # Q-12: a lesson of another group moved onto this time (same room) blocks.
    moving = _clash_group(
        world, teacher=world["teacher"], room=world["room"], weekdays=MWF, start_time=T(9, 0)
    )
    services.open_month(moving, year=2030, month=3, by=world["manager"])
    other = _clash_group(
        world, teacher=world["other_teacher"], room=world["room"], weekdays=MWF, start_time=T(15, 0)
    )
    other_lessons = services.open_month(other, year=2030, month=3, by=world["manager"])
    services.reschedule_lesson(
        other_lessons[1],
        rescheduled_to_date=D(2030, 3, 5),
        rescheduled_to_time=T(14, 0),
        by=world["manager"],
    )
    lessons = Lesson.objects.filter(group=moving, billing_month=D(2030, 3, 1))
    with pytest.raises(ValidationError) as error:
        services.reschedule_lesson(
            lessons[1],
            rescheduled_to_date=D(2030, 3, 5),
            rescheduled_to_time=T(14, 0),
            by=world["manager"],
        )
    assert "rescheduled_to_date" in error.value.message_dict


def test_moving_onto_a_catchup_is_refused(world):
    # Q-12: another room occupant (a catch-up) blocks the move.
    from apps.catchups.services import create_catchup

    moving = _clash_group(
        world, teacher=world["teacher"], room=world["room"], weekdays=MWF, start_time=T(9, 0)
    )
    services.open_month(moving, year=2030, month=3, by=world["manager"])
    create_catchup(
        world["student"],
        missed=[],
        date=D(2030, 3, 5),
        start_time=T(9, 0),
        duration_minutes=60,
        room=world["room"],
        supporter=world["supporter"],
        reason="отстаёт",
        by=world["supporter"],
    )
    lessons = Lesson.objects.filter(group=moving, billing_month=D(2030, 3, 1))
    with pytest.raises(ValidationError) as error:
        services.reschedule_lesson(
            lessons[1], rescheduled_to_date=D(2030, 3, 5), by=world["manager"]
        )
    assert "rescheduled_to_date" in error.value.message_dict


def test_moving_to_a_free_time_is_allowed(world):
    moving = _clash_group(
        world, teacher=world["teacher"], room=world["room"], weekdays=MWF, start_time=T(9, 0)
    )
    lessons = services.open_month(moving, year=2030, month=3, by=world["manager"])
    moved = services.reschedule_lesson(
        lessons[1],
        rescheduled_to_date=D(2030, 3, 5),
        rescheduled_to_time=T(14, 0),
        by=world["manager"],
    ).lesson
    assert moved.status == LessonStatus.RESCHEDULED


def test_past_booking_does_not_block_a_move(world):
    moving = _clash_group(
        world, teacher=world["teacher"], room=world["room"], weekdays=MWF, start_time=T(9, 0)
    )
    lessons = services.open_month(moving, year=2030, month=3, by=world["manager"])
    RoomBooking.objects.create(
        room=world["room"],
        date=D(2026, 11, 10),  # in the past: history, blocks nothing
        start_time=T(9, 0),
        end_time=T(10, 0),
        reason="В прошлом",
        created_by=world["manager"],
    )
    moved = services.reschedule_lesson(
        lessons[1], rescheduled_to_date=D(2030, 3, 5), by=world["manager"]
    ).lesson
    assert moved.status == LessonStatus.RESCHEDULED


def test_teachers_cancelled_lesson_that_day_does_not_block(world):
    # Q-12: the teacher's other group whose lesson on that day is cancelled
    # does not occupy the teacher.
    moving = _clash_group(
        world, teacher=world["teacher"], room=world["room"], weekdays=MWF, start_time=T(9, 0)
    )
    services.open_month(moving, year=2030, month=3, by=world["manager"])
    other = _clash_group(
        world, teacher=world["teacher"], room=world["other_room"], weekdays=TTS, start_time=T(14, 0)
    )
    services.open_month(other, year=2030, month=3, by=world["manager"])
    services.cancel_lesson(Lesson.objects.get(group=other, date=D(2030, 3, 5)), by=world["manager"])
    lessons = Lesson.objects.filter(group=moving, billing_month=D(2030, 3, 1))
    moved = services.reschedule_lesson(
        lessons[1],
        rescheduled_to_date=D(2030, 3, 5),
        rescheduled_to_time=T(14, 0),
        by=world["manager"],
    ).lesson
    assert moved.status == LessonStatus.RESCHEDULED


@pytest.mark.parametrize(("role", "action_count"), [("manager", 1), ("teacher", 0)])
def test_unopened_sheet_shows_one_action_for_roles_that_can_open_it(
    client, world, role, action_count
):
    from apps.attendance.links import open_month_url

    group = world["group"]
    client.force_login(world[role])
    html = client.get(sheet(group)).content.decode()
    assert 'class="card empty-state"' in html
    assert html.count(f'action="{open_month_url(group.pk)}"') == action_count


def test_sheet_marks_todays_lesson(client, world, september, monkeypatch):
    from apps.attendance import views as attendance_views

    today = september[3].effective_date
    monkeypatch.setattr(attendance_views.timezone, "localdate", lambda value=None: today)
    client.force_login(world["teacher"])
    html = client.get(sheet(world["group"])).content.decode()
    assert html.count('aria-current="date"') == 1
    assert "att-col-today" in html and ">сегодня<" in html
