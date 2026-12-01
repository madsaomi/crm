"""Catch-ups (apps.catchups): model rules, the absence queue, room and
supporter overlaps, statuses and cancelling, access by role, the card region
and query counts.
"""

import datetime

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.accounts.roles import Role
from apps.attendance import services as attendance_services
from apps.attendance.models import Attendance, AttendanceStatus, Lesson
from apps.catalog.models import Branch, Direction, Level, Room
from apps.catchups import queue, services
from apps.catchups.card_regions import student_catchups_region
from apps.catchups.models import CatchUp, CatchUpStatus
from apps.groups.models import Group, RoomBooking
from apps.groups.services import enroll, leave, save_booking, save_group
from apps.groups.weekdays import MWF
from apps.students.models import Contact, ContactKind, Student

pytestmark = pytest.mark.django_db

D = datetime.date
T = datetime.time
COURSE_START = D(2026, 1, 1)
COURSE_END = D(2027, 12, 31)
MONTH = D(2026, 9, 1)  # a fixed month for absences, inside the course
FREE_TIME = T(15, 0)  # a slot the MWF group (09:00–10:30) does not take

URLS = {
    "queue": "catchups:queue",
    "assign": "catchups:assign",
    "list": "catchups:catchup_list",
    "create": "catchups:catchup_create",
    "done": "catchups:catchup_done",
    "no_show": "catchups:catchup_no_show",
    "cancel": "catchups:catchup_cancel",
    "archive": "catchups:catchup_archive",
    "restore": "catchups:catchup_restore",
}


def url(name: str, pk: int | None = None) -> str:
    args = [pk] if pk is not None else []
    return reverse(URLS[name], args=args)


def _next_mwf(day: D) -> D:
    while day.weekday() not in (0, 2, 4):
        day += datetime.timedelta(days=1)
    return day


def _prev_mwf(day: D) -> D:
    while day.weekday() not in (0, 2, 4):
        day -= datetime.timedelta(days=1)
    return day


@pytest.fixture
def world(make_user):
    branch = Branch.objects.create(name="Сараев")
    direction = Direction.objects.create(name="IELTS")
    level = Level.objects.create(direction=direction, name="Pre")
    room = Room.objects.create(branch=branch, name="101", capacity=12)
    other_room = Room.objects.create(branch=branch, name="102", capacity=12)
    teacher = make_user("aysulu", Role.TEACHER, first_name="Aysulu")
    manager = make_user("mgr", Role.MANAGER, first_name="Dilnoza")
    supporter = make_user("sup", Role.SUPPORTER, first_name="Malika")
    other_supporter = make_user("sup2", Role.SUPPORTER, first_name="Zarina")
    admin = make_user("boss", Role.ADMIN)

    group = Group(
        direction=direction,
        level=level,
        teacher=teacher,
        room=room,
        weekdays=MWF,
        start_time=T(9, 0),
        duration_minutes=90,
        start_date=COURSE_START,
        end_date=COURSE_END,
        capacity=12,
        monthly_price=690_000,
    )
    save_group(group, by=manager)

    student = Student.objects.create(last_name="Иванов", first_name="Тимур")
    Contact.objects.create(student=student, phone="+998901234567", kind=ContactKind.OWN)
    enrollment = enroll(
        student, group, contract_number="LS5-101", start_date=D(2026, 9, 1), by=manager
    )
    behind = Student.objects.create(last_name="Каримов", first_name="Алишер")

    return {
        "branch": branch,
        "room": room,
        "other_room": other_room,
        "teacher": teacher,
        "manager": manager,
        "supporter": supporter,
        "other_supporter": other_supporter,
        "admin": admin,
        "group": group,
        "student": student,
        "enrollment": enrollment,
        "behind": behind,
    }


def open_september(world) -> list[Lesson]:
    attendance_services.open_month(
        world["group"], year=MONTH.year, month=MONTH.month, by=world["manager"]
    )
    return list(Lesson.objects.filter(group=world["group"], billing_month=MONTH))


def make_absence(world, *, enrollment=None, status=AttendanceStatus.ABSENT) -> Attendance:
    lessons = open_september(world)
    return attendance_services.set_attendance(
        lessons[0], enrollment or world["enrollment"], status=status, by=world["manager"]
    )


def schedule(
    world,
    *,
    student=None,
    missed=(),
    enrollment=None,
    date=None,
    start_time=FREE_TIME,
    duration=60,
    room=None,
    supporter=None,
    reason="отстаёт",
    by=None,
) -> CatchUp:
    return services.create_catchup(
        student or world["student"],
        missed=list(missed),
        enrollment=enrollment,
        date=date or _next_mwf(timezone.localdate()),
        start_time=start_time,
        duration_minutes=duration,
        room=room or world["room"],
        supporter=supporter or world["supporter"],
        reason=reason,
        by=by or world["supporter"],
    )


# --- model rules (through services) -------------------------------------------


def test_enrollment_must_belong_to_student(world):
    other = Student.objects.create(last_name="Другой", first_name="Ученик")
    other_enrollment = enroll(
        other,
        world["group"],
        contract_number="LS5-2",
        start_date=D(2026, 9, 1),
        by=world["manager"],
    )
    with pytest.raises(ValidationError) as caught:
        schedule(world, enrollment=other_enrollment)
    assert "enrollment" in caught.value.message_dict


def test_missed_must_be_absence_of_this_student(world):
    mark = make_absence(world, status=AttendanceStatus.PRESENT)
    with pytest.raises(ValidationError) as caught:
        schedule(world, missed=[mark])
    assert "missed" in caught.value.message_dict


def test_only_absences_of_the_student_are_taken(world):
    lessons = open_september(world)
    other = Student.objects.create(last_name="Петров", first_name="Пётр")
    other_enrollment = enroll(
        other,
        world["group"],
        contract_number="LS5-3",
        start_date=D(2026, 9, 1),
        by=world["manager"],
    )
    other_mark = attendance_services.set_attendance(
        lessons[0], other_enrollment, status=AttendanceStatus.ABSENT, by=world["manager"]
    )
    with pytest.raises(ValidationError) as caught:
        schedule(world, missed=[other_mark])
    assert "missed" in caught.value.message_dict


def test_one_active_catchup_per_mark(world):
    mark = make_absence(world)
    schedule(world, missed=[mark])
    with pytest.raises(ValidationError) as caught:
        schedule(world, missed=[mark])
    assert "missed" in caught.value.message_dict


def test_reason_required_for_behind_student(world):
    with pytest.raises(ValidationError) as caught:
        schedule(world, student=world["behind"], missed=[], reason="")
    assert "reason" in caught.value.message_dict


def test_enrollment_derived_from_marks(world):
    mark = make_absence(world)
    catchup = schedule(world, missed=[mark])
    assert catchup.enrollment_id == world["enrollment"].pk


# --- the queue -----------------------------------------------------------------


def test_queue_lists_absences(world):
    mark = make_absence(world)
    assert list(queue.absence_queue()) == [mark]


def test_queue_excludes_present(world):
    make_absence(world, status=AttendanceStatus.PRESENT)
    assert not queue.absence_queue().exists()


def test_queue_excludes_cancelled_lesson(world):
    mark = make_absence(world)
    attendance_services.cancel_lesson(mark.lesson, by=world["manager"])
    assert not queue.absence_queue().exists()


def test_queue_excludes_assigned(world):
    mark = make_absence(world)
    schedule(world, missed=[mark])
    assert not queue.absence_queue().exists()


def test_queue_returns_after_cancel(world):
    mark = make_absence(world)
    catchup = schedule(world, missed=[mark])
    assert not queue.absence_queue().exists()
    services.cancel_catchup(catchup, reason="отменили", by=world["supporter"])
    assert list(queue.absence_queue()) == [mark]


def test_queue_excludes_left_student(world):
    make_absence(world)
    leave(world["enrollment"], end_date=D(2026, 9, 30), left_reason="ушёл", by=world["manager"])
    assert not queue.absence_queue().exists()


def test_queue_filters_by_branch_and_group(world, make_user):
    make_absence(world)
    other_branch = Branch.objects.create(name="Универ")
    other_room = Room.objects.create(branch=other_branch, name="A1", capacity=10)
    other_teacher = make_user("bekzod", Role.TEACHER, first_name="Bekzod")
    other_group = Group(
        direction=world["group"].direction,
        level=world["group"].level,
        teacher=other_teacher,
        room=other_room,
        weekdays=MWF,
        start_time=T(9, 0),
        duration_minutes=90,
        start_date=COURSE_START,
        end_date=COURSE_END,
        capacity=10,
        monthly_price=690_000,
    )
    save_group(other_group, by=world["manager"])
    assert queue.absence_queue(branch=other_branch.pk).count() == 0
    assert queue.absence_queue(group=world["group"].pk).count() == 1


def test_queue_query_count_does_not_grow(world, client):
    lessons = open_september(world)
    for i in range(5):
        student = Student.objects.create(last_name=f"Ф{i}", first_name="У")
        enrollment = enroll(
            student,
            world["group"],
            contract_number=f"LS5-9{i}",
            start_date=D(2026, 9, 1),
            by=world["manager"],
        )
        attendance_services.set_attendance(
            lessons[0], enrollment, status=AttendanceStatus.ABSENT, by=world["manager"]
        )
    client.force_login(world["supporter"])
    with CaptureQueriesContext(connection) as captured:
        response = client.get(url("queue"))
    assert response.status_code == 200
    assert len(captured.captured_queries) < 20


# --- overlaps ------------------------------------------------------------------


def test_refuses_group_clash(world):
    clash = _next_mwf(timezone.localdate())
    with pytest.raises(ValidationError) as caught:
        schedule(world, date=clash, start_time=T(9, 30))
    assert "room" in caught.value.message_dict


def test_refuses_booking_clash(world):
    day = _next_mwf(timezone.localdate())
    booking = RoomBooking(
        room=world["room"], date=day, start_time=T(12, 0), end_time=T(13, 0), reason="собрание"
    )
    save_booking(booking, by=world["manager"])
    with pytest.raises(ValidationError) as caught:
        schedule(world, date=day, start_time=T(12, 30))
    assert "room" in caught.value.message_dict


def test_refuses_another_catchup_in_room(world):
    day = _next_mwf(timezone.localdate())
    schedule(world, date=day, start_time=T(15, 0), room=world["room"], supporter=world["supporter"])
    with pytest.raises(ValidationError) as caught:
        schedule(
            world,
            date=day,
            start_time=T(15, 30),
            room=world["room"],
            supporter=world["other_supporter"],
        )
    assert "room" in caught.value.message_dict


def test_refuses_supporter_busy(world):
    day = _next_mwf(timezone.localdate())
    schedule(
        world,
        date=day,
        start_time=T(15, 0),
        room=world["room"],
        supporter=world["supporter"],
    )
    with pytest.raises(ValidationError) as caught:
        schedule(
            world,
            date=day,
            start_time=T(15, 30),
            room=world["other_room"],
            supporter=world["supporter"],
        )
    assert "supporter" in caught.value.message_dict


def test_past_catchup_blocks_nothing(world):
    past = _prev_mwf(timezone.localdate())
    schedule(world, date=past, start_time=T(9, 30))  # the group runs then, but it is past


def test_free_slot_is_accepted(world):
    day = _next_mwf(timezone.localdate())
    catchup = schedule(world, date=day, start_time=T(15, 0))
    assert catchup.status == CatchUpStatus.PLANNED


# --- statuses and cancelling ---------------------------------------------------


def test_mark_done_and_no_show(world):
    catchup = schedule(world)
    services.mark_catchup(catchup, status=CatchUpStatus.DONE, by=world["supporter"])
    catchup.refresh_from_db()
    assert catchup.status == CatchUpStatus.DONE
    with pytest.raises(ValidationError):
        services.mark_catchup(catchup, status=CatchUpStatus.NO_SHOW, by=world["supporter"])


def test_cancel_requires_reason(world):
    catchup = schedule(world)
    with pytest.raises(ValidationError) as caught:
        services.cancel_catchup(catchup, reason="", by=world["supporter"])
    assert "cancel_reason" in caught.value.message_dict


def test_cancel_frees_the_mark(world):
    mark = make_absence(world)
    catchup = schedule(world, missed=[mark])
    services.cancel_catchup(catchup, reason="перенесли", by=world["supporter"])
    assert list(queue.absence_queue()) == [mark]


def test_cancel_is_idempotent_refusal(world):
    catchup = schedule(world)
    services.cancel_catchup(catchup, reason="перенесли", by=world["supporter"])
    with pytest.raises(ValidationError):
        services.cancel_catchup(catchup, reason="ещё раз", by=world["supporter"])


def test_archive_and_restore(world):
    mark = make_absence(world)
    catchup = schedule(world, missed=[mark])
    assert services.archive_catchup(catchup, by=world["supporter"])
    assert list(queue.absence_queue()) == [mark]  # archiving frees the mark
    assert services.restore_catchup(catchup, by=world["admin"])
    assert not queue.absence_queue().exists()  # restored and re-claimed


# --- access by role ------------------------------------------------------------


@pytest.mark.parametrize("role", [Role.ADMIN, Role.MANAGER, Role.SUPPORTER])
def test_read_roles_open_the_queue_and_list(world, client, make_user, role):
    client.force_login(make_user(role.lower(), role))
    assert client.get(url("queue")).status_code == 200
    assert client.get(url("list")).status_code == 200


def test_teacher_gets_403(world, client):
    client.force_login(world["teacher"])
    assert client.get(url("queue")).status_code == 403
    assert client.get(url("list")).status_code == 403


def test_manager_cannot_write(world, client):
    mark = make_absence(world)
    catchup = schedule(world, missed=[mark])
    client.force_login(world["manager"])
    assert client.get(url("create")).status_code == 403
    assert client.post(url("done", catchup.pk)).status_code == 403
    assert client.post(url("archive", catchup.pk)).status_code == 403


def test_supporter_can_write(world, client):
    mark = make_absence(world)
    catchup = schedule(world, missed=[mark])
    client.force_login(world["supporter"])
    assert client.post(url("done", catchup.pk)).status_code == 302
    assert CatchUp.objects.get(pk=catchup.pk).status == CatchUpStatus.DONE


def test_only_admin_restores(world, client):
    catchup = schedule(world)
    services.archive_catchup(catchup, by=world["supporter"])
    client.force_login(world["supporter"])
    assert client.post(url("restore", catchup.pk)).status_code == 403
    client.force_login(world["admin"])
    assert client.post(url("restore", catchup.pk)).status_code == 302
    assert not CatchUp.objects.get(pk=catchup.pk).is_archived


def test_anonymous_is_redirected(world, client):
    assert client.get(url("queue")).status_code == 302


def test_create_form_searches_by_phone(world, client):
    client.force_login(world["supporter"])
    response = client.get(reverse("catchups:catchup_create") + "?q=901234567")
    assert world["student"].full_name in response.content.decode()
    missing = client.get(reverse("catchups:catchup_create") + "?q=999999999")
    assert world["student"].full_name not in missing.content.decode()


def test_assign_requires_one_student(world, client):
    make_absence(world)
    other = Student.objects.create(last_name="Петров", first_name="Пётр")
    other_enrollment = enroll(
        other,
        world["group"],
        contract_number="LS5-7",
        start_date=D(2026, 9, 1),
        by=world["manager"],
    )
    attendance_services.set_attendance(
        Lesson.objects.filter(group=world["group"]).first(),
        other_enrollment,
        status=AttendanceStatus.ABSENT,
        by=world["manager"],
    )
    marks = list(Attendance.objects.filter(status=AttendanceStatus.ABSENT))
    client.force_login(world["supporter"])
    response = client.post(url("assign"), {"missed": [m.pk for m in marks]})
    assert response.status_code == 302
    assert "student=" not in response["Location"]  # refused: two students


# --- the card region -----------------------------------------------------------


def test_student_region_lists_unclaimed_absences(world):
    mark = make_absence(world)
    content = student_catchups_region(world["student"], world["supporter"])
    assert content is not None
    assert [a.pk for a in content.context["absences"]] == [mark.pk]
    assert content.context["create_url"] is not None


def test_student_region_lists_catchups(world):
    mark = make_absence(world)
    catchup = schedule(world, missed=[mark])
    content = student_catchups_region(world["student"], world["supporter"])
    assert content is not None
    assert [a.pk for a in content.context["absences"]] == []  # claimed now
    assert [r["catchup"].pk for r in content.context["rows"]] == [catchup.pk]


def test_student_region_hidden_for_teacher(world):
    assert student_catchups_region(world["student"], world["teacher"]) is None


def test_no_phone_leaks_in_queue_and_list(world, client):
    make_absence(world)
    client.force_login(world["supporter"])
    for name in ("queue", "list"):
        response = client.get(url(name))
        assert "901234567" not in response.content.decode()
