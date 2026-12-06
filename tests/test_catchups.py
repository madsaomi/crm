"""Catch-ups (apps.catchups): model rules, the absence queue, room and
supporter overlaps, statuses and cancelling, access by role, the card region
and query counts.
"""

import datetime
from unittest.mock import AsyncMock

import pytest
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from apps.accounts.roles import Role
from apps.attendance import services as attendance_services
from apps.attendance.models import Attendance, AttendanceStatus, Lesson
from apps.catalog.models import Branch, Direction, Level, Room
from apps.catchups import links, queue, services
from apps.catchups.card_regions import student_catchups_region
from apps.catchups.models import CatchUp, CatchUpStatus
from apps.catchups.realtime import LIST_TOPIC, QUEUE_TOPIC, student_topic
from apps.core.versions import record_version
from apps.groups.models import Group, RoomBooking
from apps.groups.services import enroll, leave, save_booking, save_group
from apps.groups.weekdays import MWF
from apps.realtime import publish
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
    """The first Mon/Wed/Fri strictly after ``day`` (today itself is neither
    past nor fully future, so tests never land on it)."""
    day += datetime.timedelta(days=1)
    while day.weekday() not in (0, 2, 4):
        day += datetime.timedelta(days=1)
    return day


def _prev_mwf(day: D) -> D:
    """The last Mon/Wed/Fri strictly before ``day``."""
    day -= datetime.timedelta(days=1)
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


def test_create_catchup_locks_in_the_project_order(world, locked_models):
    locked_models.clear()

    schedule(world)

    locked_models.assert_in_order()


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
    counter = 0

    def _add_absences(n: int) -> None:
        nonlocal counter
        lessons = open_september(world)
        for _ in range(n):
            student = Student.objects.create(last_name=f"Ф{counter}", first_name="У")
            enrollment = enroll(
                student,
                world["group"],
                contract_number=f"LS5-9{counter}",
                start_date=D(2026, 9, 1),
                by=world["manager"],
            )
            attendance_services.set_attendance(
                lessons[0], enrollment, status=AttendanceStatus.ABSENT, by=world["manager"]
            )
            counter += 1

    client.force_login(world["supporter"])
    _add_absences(2)
    with CaptureQueriesContext(connection) as small:
        response = client.get(url("queue"))
    assert response.status_code == 200
    _add_absences(5)
    with CaptureQueriesContext(connection) as large:
        response = client.get(url("queue"))
    assert response.status_code == 200
    assert len(large.captured_queries) == len(small.captured_queries)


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
    catchup = schedule(world, date=past, start_time=T(9, 30))  # the group runs then, but it is past
    assert catchup.status == CatchUpStatus.PLANNED
    assert catchup.pk is not None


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
    with pytest.raises(ValidationError) as caught:
        services.cancel_catchup(catchup, reason="ещё раз", by=world["supporter"])
    assert caught.value.messages  # an actual refusal, not a silent no-op
    catchup.refresh_from_db()
    assert catchup.status == CatchUpStatus.CANCELLED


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
    response = client.post(url("done", catchup.pk), {"record_version": record_version(catchup)})
    assert response.status_code == 302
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


def test_queue_links_all_absences_of_a_student(world, client):
    lessons = open_september(world)
    other = Student.objects.create(last_name="Петров", first_name="Пётр")
    other_enrollment = enroll(
        other,
        world["group"],
        contract_number="LS5-8",
        start_date=D(2026, 9, 1),
        by=world["manager"],
    )

    def absent(lesson, enrollment):
        return attendance_services.set_attendance(
            lesson, enrollment, status=AttendanceStatus.ABSENT, by=world["manager"]
        )

    first = absent(lessons[0], world["enrollment"])
    theirs = absent(lessons[1], other_enrollment)
    second = absent(lessons[2], world["enrollment"])
    both = links.create_url(
        world["student"].pk, missed=[first.pk, second.pk], next_url=links.queue_url()
    )
    single = links.create_url(other.pk, missed=[theirs.pk], next_url=links.queue_url())

    client.force_login(world["supporter"])
    response = client.get(url("queue"))
    content = response.content.decode()
    assert escape(both) in content and escape(single) in content
    # One button per student, on their first row only.
    assert [row.get("count") for row in response.context["rows"]] == [2, 1, None]

    form = client.get(both).context["form"]
    assert form.initial["missed"] == [str(first.pk), str(second.pk)]

    client.force_login(world["manager"])  # reads the queue, schedules nothing
    content = client.get(url("queue")).content.decode()
    assert escape(both) not in content and escape(single) not in content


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


# --- S10-01: a behind-student catch-up must not empty the queue ----------------


def test_behind_catchup_does_not_empty_queue(world):
    mark = make_absence(world)
    schedule(world, student=world["behind"], missed=[], reason="отстаёт")
    assert list(queue.absence_queue()) == [mark]


# --- S10-02: restoring a live catch-up re-checks its marks ---------------------


def test_restore_done_catchup_refuses_claimed_mark(world):
    mark = make_absence(world)
    catchup = schedule(world, missed=[mark])
    services.mark_catchup(catchup, status=CatchUpStatus.DONE, by=world["supporter"])
    assert services.archive_catchup(catchup, by=world["supporter"])
    assert list(queue.absence_queue()) == [mark]  # archived → the mark is free
    schedule(world, missed=[mark])  # another catch-up takes it
    with pytest.raises(ValidationError):
        services.restore_catchup(catchup, by=world["admin"])


# --- S10-04: editing a catch-up -------------------------------------------------


def test_update_catchup_moves_slot(world):
    mark = make_absence(world)
    catchup = schedule(world, missed=[mark], start_time=T(15, 0))
    new_day = _next_mwf(timezone.localdate()) + datetime.timedelta(days=1)
    updated = services.update_catchup(
        catchup,
        date=new_day,
        start_time=T(16, 0),
        duration_minutes=90,
        room=world["other_room"],
        supporter=world["other_supporter"],
        reason="",
        note="перенесли",
        by=world["supporter"],
    )
    updated.refresh_from_db()
    assert updated.date == new_day
    assert updated.start_time == T(16, 0)
    assert updated.duration_minutes == 90
    assert updated.room_id == world["other_room"].pk
    assert updated.supporter_id == world["other_supporter"].pk


def test_update_catchup_refuses_non_planned(world):
    catchup = schedule(world)
    services.mark_catchup(catchup, status=CatchUpStatus.DONE, by=world["supporter"])
    with pytest.raises(ValidationError) as caught:
        services.update_catchup(
            catchup,
            date=_next_mwf(timezone.localdate()),
            start_time=T(16, 0),
            duration_minutes=60,
            room=world["room"],
            supporter=world["supporter"],
            by=world["supporter"],
        )
    assert "status" in caught.value.message_dict


def test_update_catchup_refuses_room_clash(world):
    catchup = schedule(world, start_time=T(15, 0))
    with pytest.raises(ValidationError) as caught:
        services.update_catchup(
            catchup,
            date=_next_mwf(timezone.localdate()),
            start_time=T(9, 30),
            duration_minutes=60,
            room=world["room"],
            supporter=world["supporter"],
            by=world["supporter"],
        )
    assert "room" in caught.value.message_dict


def test_update_catchup_ignores_itself(world):
    mark = make_absence(world)
    catchup = schedule(world, missed=[mark], start_time=T(15, 0))
    services.update_catchup(
        catchup,
        date=catchup.date,
        start_time=catchup.start_time,
        duration_minutes=catchup.duration_minutes,
        room=catchup.room,
        supporter=catchup.supporter,
        by=world["supporter"],
    )
    catchup.refresh_from_db()
    assert catchup.status == CatchUpStatus.PLANNED


def test_update_catchup_edit_screen_for_planned_only(world, client):
    catchup = schedule(world)
    client.force_login(world["supporter"])
    path = reverse("catchups:catchup_update", args=[catchup.pk])
    form = client.get(path).context["form"]
    services.mark_catchup(catchup, status=CatchUpStatus.DONE, by=world["other_supporter"])
    response = client.post(
        path,
        {
            "date": "2026-12-07",
            "start_time": "16:00",
            "duration_minutes": "60",
            "room": world["room"].pk,
            "supporter": world["supporter"].pk,
            "reason": "",
            "note": "",
            "record_version": form.initial["record_version"],
        },
    )
    assert response.status_code == 200  # re-rendered with the refusal
    assert response.context["form"].has_error(NON_FIELD_ERRORS, "stale_record")
    assert str(world["other_supporter"]) in str(response.context["form"].non_field_errors())
    catchup.refresh_from_db()
    assert catchup.status == CatchUpStatus.DONE


@pytest.mark.parametrize("action", ["done", "no_show"])
def test_result_form_rejects_stale_slot(world, client, action):
    catchup = schedule(world)
    current = record_version(catchup)
    client.force_login(world["supporter"])
    for path in (url("list"), world["student"].get_absolute_url()):
        assert f'name="record_version" value="{current}"' in client.get(path).content.decode()

    moved = services.update_catchup(
        catchup,
        date=catchup.date,
        start_time=T(16, 0),
        duration_minutes=60,
        room=world["room"],
        supporter=world["supporter"],
        reason=catchup.reason,
        by=world["other_supporter"],
    )
    response = client.post(url(action, catchup.pk), {"record_version": current}, follow=True)
    assert any(str(world["other_supporter"]) in str(msg) for msg in response.context["messages"])
    catchup.refresh_from_db()
    assert catchup.status == CatchUpStatus.PLANNED
    assert record_version(catchup) == record_version(moved)


def test_live_catchup_fragments(world, client):
    student = world["student"]
    client.force_login(world["supporter"])

    def fragment(path, target):
        response = client.get(
            path, headers={"HX-Request": "true", "HX-Target": target, "X-CRM-Live": "1"}
        )
        assert response.status_code == 200
        assert response["Cache-Control"] == "private, no-store"
        return response.content.decode()

    queue_path = url("queue") + f"?branch={world['branch'].pk}"
    mark = make_absence(world, status=AttendanceStatus.EXCUSED)
    assert student.full_name in fragment(queue_path, "catchup-queue")
    catchup = schedule(world, student=student, missed=[mark])
    assert student.full_name not in fragment(queue_path, "catchup-queue")
    assert student.full_name in fragment(url("list"), "live-list")
    assert record_version(catchup) in fragment(student.get_absolute_url(), "student-catchups")


@pytest.mark.parametrize("mode,layout", [("day", "rooms"), ("set", "times")])
def test_schedule_shows_planned_catchups_and_hides_student_from_teacher(
    world, client, mode, layout
):
    monday = D(2026, 9, 7)
    catchup = schedule(world, date=monday)
    tuesday = schedule(world, date=monday + datetime.timedelta(days=1), student=world["behind"])
    archived = schedule(world, date=monday, start_time=T(16, 0))
    done = schedule(world, date=monday, start_time=T(17, 0))
    services.archive_catchup(archived, by=world["admin"])
    services.mark_catchup(done, status=CatchUpStatus.DONE, by=world["supporter"])
    day = monday if mode == "day" else tuesday.date
    path = reverse("schedule:grid") + f"?date={day}&mode={mode}&days=mwf&layout={layout}"

    client.force_login(world["manager"])
    page = client.get(path)
    student_url = f"{catchup.student.get_absolute_url()}#student-catchups"
    assert f'href="{student_url}"' in page.content.decode()
    assert "Отработка: Иванов Т." in page.content.decode()
    assert "15:00–16:00" in page.content.decode()
    assert page.content.decode().count('class="grid-block tint-catchup"') == 1

    client.force_login(world["teacher"])
    body = client.get(path).content.decode()
    assert "Занято" in body
    assert "Иванов" not in body
    assert student_url not in body
    assert 'class="grid-block tint-catchup"' in body


def test_schedule_query_count_does_not_grow_with_catchups(world, client):
    date = D(2026, 9, 7)
    path = reverse("schedule:grid") + f"?date={date}&mode=day"
    schedule(world, date=date)
    client.force_login(world["manager"])
    assert client.get(path).status_code == 200  # Initialize the saved layout in the session.
    with CaptureQueriesContext(connection) as one:
        assert client.get(path).status_code == 200
    for hour in range(16, 20):
        schedule(world, date=date, start_time=T(hour, 0))
    with CaptureQueriesContext(connection) as several:
        page = client.get(path)
        assert page.content.decode().count('class="grid-block tint-catchup"') == 5
    assert len(one) == len(several)


def test_catchup_and_absence_publish_only_on_commit(
    world, monkeypatch, django_capture_on_commit_callbacks
):
    send = AsyncMock()
    monkeypatch.setattr(publish.get_channel_layer(), "group_send", send)

    def sent_topics():
        return {call.args[0] for call in send.await_args_list}

    with django_capture_on_commit_callbacks(execute=True):
        mark = make_absence(world)
        assert not send.called
    assert {QUEUE_TOPIC, student_topic(world["student"].pk)} <= sent_topics()
    send.reset_mock()

    with django_capture_on_commit_callbacks(execute=True):
        with pytest.raises(ValueError), transaction.atomic():
            schedule(world, student=world["student"], missed=[mark])
            raise ValueError("rollback")
    assert not send.called

    with django_capture_on_commit_callbacks(execute=True):
        catchup = schedule(world, student=world["student"], missed=[mark])
        assert not send.called
    assert sent_topics() == {LIST_TOPIC, QUEUE_TOPIC, student_topic(catchup.student_id)}


# --- S10-05: groups and bookings refuse future catch-ups -----------------------


def _new_group(world, *, room, teacher, start_time=None):
    return Group(
        direction=world["group"].direction,
        level=world["group"].level,
        teacher=teacher,
        room=room,
        weekdays=MWF,
        start_time=start_time or T(9, 0),
        duration_minutes=90,
        start_date=COURSE_START,
        end_date=COURSE_END,
        capacity=10,
        monthly_price=690_000,
    )


def test_group_refuses_future_catchup(world, make_user):
    day = _next_mwf(timezone.localdate())
    schedule(world, date=day, start_time=T(9, 0), room=world["other_room"])
    other_teacher = make_user("kate", Role.TEACHER, first_name="Kate")
    with pytest.raises(ValidationError) as caught:
        save_group(
            _new_group(world, room=world["other_room"], teacher=other_teacher),
            by=world["manager"],
        )
    assert "room" in caught.value.message_dict


def test_past_catchup_does_not_block_group(world, make_user):
    past = _prev_mwf(timezone.localdate())
    schedule(world, date=past, start_time=T(9, 0), room=world["other_room"])
    other_teacher = make_user("kate", Role.TEACHER, first_name="Kate")
    group = _new_group(world, room=world["other_room"], teacher=other_teacher)
    save_group(group, by=world["manager"])
    assert group.pk is not None


def test_booking_refuses_future_catchup(world):
    day = _next_mwf(timezone.localdate())
    schedule(world, date=day, start_time=T(12, 0), room=world["room"])
    booking = RoomBooking(
        room=world["room"], date=day, start_time=T(12, 0), end_time=T(13, 0), reason="собрание"
    )
    with pytest.raises(ValidationError) as caught:
        save_booking(booking, by=world["manager"])
    assert "room" in caught.value.message_dict


# --- S10-07: the supporter and the enrollment are validated --------------------


def test_supporter_must_be_active(world, make_user):
    inactive = make_user("inactive", Role.SUPPORTER, is_active=False)
    with pytest.raises(ValidationError) as caught:
        schedule(world, supporter=inactive)
    assert "supporter" in caught.value.message_dict


def test_supporter_must_have_supporter_role(world):
    with pytest.raises(ValidationError) as caught:
        schedule(world, supporter=world["manager"])
    assert "supporter" in caught.value.message_dict


def test_enrollment_must_match_the_marks(world, make_user):
    mark = make_absence(world)
    other_teacher = make_user("kate", Role.TEACHER, first_name="Kate")
    other_group = _new_group(world, room=world["other_room"], teacher=other_teacher)
    save_group(other_group, by=world["manager"])
    other_enrollment = enroll(
        world["student"],
        other_group,
        contract_number="LS5-X",
        start_date=D(2026, 9, 1),
        by=world["manager"],
    )
    with pytest.raises(ValidationError) as caught:
        schedule(world, missed=[mark], enrollment=other_enrollment)
    assert "enrollment" in caught.value.message_dict


# --- S10-08: a forged non-decimal id must not 500 ------------------------------


def test_assign_ignores_non_decimal_ids(world, client):
    make_absence(world)
    client.force_login(world["supporter"])
    response = client.post(url("assign"), {"missed": ["²"]})
    assert response.status_code == 302


# --- S10-09: the queue's «Reset» goes back to the queue ------------------------


def test_queue_reset_links_to_queue(world, client):
    make_absence(world)
    client.force_login(world["supporter"])
    response = client.get(reverse("catchups:queue") + f"?group={world['group'].pk}")
    body = response.content.decode()
    assert f'href="{reverse("catchups:queue")}" class="btn"' in body
    assert f'href="{reverse("catchups:catchup_list")}" class="btn"' not in body


# --- S10-03: the form loads the selected student's absences --------------------


def test_create_form_loads_selected_student_absences(world, client):
    mark = make_absence(world)
    client.force_login(world["supporter"])
    response = client.get(reverse("catchups:catchup_create") + f"?student={world['student'].pk}")
    assert response.status_code == 200
    body = response.content.decode()
    assert f'name="missed" value="{mark.pk}"' in body
    assert '<select name="student"' in body and 'id="id_student"' in body
    assert 'role="combobox"' in body
    assert 'name="load_missed"' in body

    fragment = client.get(
        url("create"), {"student_missed": "1", "student": world["student"].pk}
    ).content.decode()
    assert f'name="missed" value="{mark.pk}"' in fragment
    assert "<form" not in fragment
    other = client.get(
        url("create"), {"student_missed": "1", "student": world["behind"].pk}
    ).content.decode()
    assert f'name="missed" value="{mark.pk}"' not in other


def test_create_form_preserves_values_when_loading_absences_and_saves(world, client):
    mark = make_absence(world)
    client.force_login(world["supporter"])
    data = {
        "student": world["student"].pk,
        "date": _next_mwf(timezone.localdate()).isoformat(),
        "start_time": "15:00",
        "duration_minutes": "60",
        "room": world["room"].pk,
        "supporter": world["supporter"].pk,
        "reason": "",
        "note": "Keep this note",
    }
    fallback = client.post(url("create"), {**data, "load_missed": "1"})
    assert fallback.status_code == 200
    assert fallback.context["form"]["note"].value() == "Keep this note"
    assert f'name="missed" value="{mark.pk}"' in fallback.content.decode()
    assert not CatchUp.objects.exists()

    response = client.post(url("create"), {**data, "missed": [mark.pk]})
    assert response.status_code == 302
    catchup = CatchUp.objects.get()
    assert catchup.student == world["student"]
    assert catchup.note == "Keep this note"


# --- access gaps (review item 13) ----------------------------------------------


def test_manager_and_teacher_cannot_cancel(world, client):
    catchup = schedule(world)
    for user in (world["manager"], world["teacher"]):
        client.force_login(user)
        assert client.post(url("cancel", catchup.pk), {"cancel_reason": "x"}).status_code == 403


def test_teacher_has_no_catchups_header_link(world, client):
    client.force_login(world["teacher"])
    response = client.get(reverse("dashboard:home"))
    assert reverse("catchups:queue") not in response.content.decode()


def test_supporter_has_catchups_header_link(world, client):
    client.force_login(world["supporter"])
    response = client.get(reverse("dashboard:home"))
    assert reverse("catchups:queue") in response.content.decode()


def test_create_form_rejects_foreign_missed(world, client):
    lessons = open_september(world)
    other = Student.objects.create(last_name="Петров", first_name="Пётр")
    other_enrollment = enroll(
        other,
        world["group"],
        contract_number="LS5-9",
        start_date=D(2026, 9, 1),
        by=world["manager"],
    )
    other_mark = attendance_services.set_attendance(
        lessons[0], other_enrollment, status=AttendanceStatus.ABSENT, by=world["manager"]
    )
    client.force_login(world["supporter"])
    response = client.post(
        reverse("catchups:catchup_create"),
        {
            "student": world["student"].pk,
            "missed": [other_mark.pk],
            "date": "2026-12-07",
            "start_time": "15:00",
            "duration_minutes": "60",
            "room": world["room"].pk,
            "supporter": world["supporter"].pk,
            "reason": "",
            "note": "",
        },
    )
    assert response.status_code == 200
    assert CatchUp.objects.count() == 0


# --- S10-10: one lesson date everywhere — the actual one -----------------------


def test_list_shows_effective_lesson_date(world, client):
    lessons = open_september(world)
    mark = attendance_services.set_attendance(
        lessons[0], world["enrollment"], status=AttendanceStatus.ABSENT, by=world["manager"]
    )
    schedule(world, missed=[mark])
    new_day = lessons[0].date + datetime.timedelta(days=1)  # never an MWF day
    attendance_services.reschedule_lesson(
        lessons[0], rescheduled_to_date=new_day, by=world["manager"]
    )
    client.force_login(world["supporter"])
    response = client.get(url("list"))
    assert f"{new_day:%d.%m}" in response.content.decode()


def test_catchup_list_keeps_date_and_time_together(world, client):
    catchup = schedule(world)
    client.force_login(world["supporter"])

    html = client.get(url("list")).content.decode()
    assert (
        f'<td class="whitespace-nowrap">{catchup.date:%d.%m.%Y} '
        f"{catchup.start_time:%H:%M}</td>" in html
    )


# --- query counts: the list and the card region stay flat ----------------------


def test_list_query_count_does_not_grow(world, client):
    def _add_behind(n: int, day: D) -> None:
        for i in range(n):
            student = Student.objects.create(last_name=f"О{i}", first_name="У")
            schedule(
                world,
                student=student,
                missed=[],
                reason="отстаёт",
                date=day + datetime.timedelta(days=i),
                start_time=T(15, 0),
            )

    base = _next_mwf(timezone.localdate())
    _add_behind(3, base)
    client.force_login(world["supporter"])
    with CaptureQueriesContext(connection) as small:
        response = client.get(url("list"))
    assert response.status_code == 200
    _add_behind(5, base + datetime.timedelta(days=10))
    with CaptureQueriesContext(connection) as large:
        response = client.get(url("list"))
    assert response.status_code == 200
    assert len(large.captured_queries) == len(small.captured_queries)


def test_student_region_query_count_does_not_grow(world):
    lessons = open_september(world)

    def _mark(n: int) -> None:
        for i in range(n):
            attendance_services.set_attendance(
                lessons[i], world["enrollment"], status=AttendanceStatus.ABSENT, by=world["manager"]
            )

    _mark(3)
    with CaptureQueriesContext(connection) as small:
        student_catchups_region(world["student"], world["supporter"])
    _mark(3)
    with CaptureQueriesContext(connection) as large:
        student_catchups_region(world["student"], world["supporter"])
    assert len(large.captured_queries) == len(small.captured_queries)


# --- Q-21: the «Worked off» badge on the attendance sheet -----------------------


def _sheet_html(client, group, month="2026-09"):
    url = f"{reverse('attendance:group_attendance', args=[group.pk])}?month={month}"
    response = client.get(url)
    assert response.status_code == 200
    return response.content.decode()


def _done_catchup(world, *, mark, date=None) -> CatchUp:
    catchup = schedule(world, missed=[mark], date=date or D(2026, 9, 10))
    services.mark_catchup(catchup, status=CatchUpStatus.DONE, by=world["supporter"])
    return catchup


def test_done_catchup_shows_worked_off_badge(world, client):
    mark = make_absence(world)
    _done_catchup(world, mark=mark)
    client.force_login(world["manager"])
    html = _sheet_html(client, world["group"])
    assert "Отработано 10.09" in html
    assert "mark-note" in html


def test_no_badge_for_planned_catchup(world, client):
    mark = make_absence(world)
    schedule(world, missed=[mark], date=D(2026, 9, 10))  # still planned
    client.force_login(world["manager"])
    html = _sheet_html(client, world["group"])
    assert "mark-note" not in html
    assert "Отработано" not in html


def test_cancelled_catchup_removes_the_badge(world, client):
    mark = make_absence(world)
    catchup = _done_catchup(world, mark=mark)
    services.cancel_catchup(catchup, reason="отменили", by=world["supporter"])
    client.force_login(world["manager"])
    html = _sheet_html(client, world["group"])
    assert "mark-note" not in html
    assert "Отработано" not in html


def test_teacher_sees_the_badge(world, client):
    mark = make_absence(world)
    _done_catchup(world, mark=mark)
    client.force_login(world["teacher"])
    html = _sheet_html(client, world["group"])
    assert "Отработано 10.09" in html


def test_sheet_query_count_does_not_grow_with_badges(world, client):
    lessons = open_september(world)
    counter = 0

    def _add_badged_absence() -> None:
        nonlocal counter
        student = Student.objects.create(last_name=f"Ф{counter}", first_name="У")
        enrollment = enroll(
            student,
            world["group"],
            contract_number=f"LS-Q21-{counter}",
            start_date=D(2026, 9, 1),
            by=world["manager"],
        )
        mark = attendance_services.set_attendance(
            lessons[0], enrollment, status=AttendanceStatus.ABSENT, by=world["manager"]
        )
        catchup = services.create_catchup(
            student,
            missed=[mark],
            date=D(2026, 9, 10),
            start_time=T(15, 0),
            duration_minutes=60,
            room=world["room"],
            supporter=world["supporter"],
            by=world["supporter"],
        )
        services.mark_catchup(catchup, status=CatchUpStatus.DONE, by=world["supporter"])
        counter += 1

    client.force_login(world["manager"])
    _add_badged_absence()
    _add_badged_absence()
    with CaptureQueriesContext(connection) as small:
        response = client.get(
            f"{reverse('attendance:group_attendance', args=[world['group'].pk])}?month=2026-09"
        )
    assert response.status_code == 200
    _add_badged_absence()
    _add_badged_absence()
    with CaptureQueriesContext(connection) as large:
        response = client.get(
            f"{reverse('attendance:group_attendance', args=[world['group'].pk])}?month=2026-09"
        )
    assert response.status_code == 200
    assert len(large.captured_queries) == len(small.captured_queries)


def test_marking_done_publishes_the_sheet_change(world, monkeypatch):
    from apps.catchups import services as catchup_services

    mark = make_absence(world)
    catchup = schedule(world, missed=[mark], date=D(2026, 9, 10))
    calls = []
    monkeypatch.setattr(
        catchup_services, "attendance_changed", lambda group_id, by: calls.append(group_id)
    )
    catchup_services.mark_catchup(catchup, status=CatchUpStatus.DONE, by=world["supporter"])
    assert calls == [world["group"].pk]


def test_cancelling_done_publishes_the_sheet_change(world, monkeypatch):
    from apps.catchups import services as catchup_services

    mark = make_absence(world)
    catchup = _done_catchup(world, mark=mark)
    calls = []
    monkeypatch.setattr(
        catchup_services, "attendance_changed", lambda group_id, by: calls.append(group_id)
    )
    catchup_services.cancel_catchup(catchup, reason="отменили", by=world["supporter"])
    assert calls == [world["group"].pk]


def test_queue_offers_a_catchup_without_absence_to_writers_only(world, client):
    """S10-12: a student falling behind has no absence to tick; the queue links
    to the empty form, for those who may assign catch-ups."""
    form_url = reverse("catchups:catchup_create")
    client.force_login(world["supporter"])
    page = client.get(url("queue"), HTTP_ACCEPT_LANGUAGE="ru").content.decode()
    assert "Отработка без пропуска" in page
    assert f'href="{form_url}?next=' in page
    client.force_login(world["manager"])
    assert "Отработка без пропуска" not in client.get(url("queue")).content.decode()
