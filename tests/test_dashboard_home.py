"""Home page «My groups» (task 07b, SPEC §5.4.1): each column, who sees what,
no money for teachers and supporters, and a query count that does not grow
with the number of groups.

«Today» is 20.09.2026; September 2026 (Mon/Wed/Fri) is the month the groups open.
"""

import datetime
import re

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.accounts.roles import Role
from apps.attendance import services as attendance
from apps.attendance.models import AttendanceStatus, Lesson
from apps.billing import services as billing
from apps.billing.models import PaymentMethod
from apps.catalog.models import Branch, Direction, Level, Room
from apps.groups.models import Group, GroupStatus
from apps.groups.services import enroll, leave, save_group
from apps.groups.weekdays import MWF
from apps.manager_home.my_groups import my_groups_rows, wants_all_groups
from apps.students.models import Student

pytestmark = pytest.mark.django_db

D = datetime.date
TODAY = D(2026, 9, 20)
SEPTEMBER = D(2026, 9, 1)
TOGGLE = 'href="/?all=1"'
ABSENT, EXCUSED, PRESENT = (
    AttendanceStatus.ABSENT,
    AttendanceStatus.EXCUSED,
    AttendanceStatus.PRESENT,
)


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr("django.utils.timezone.localdate", lambda *a, **k: TODAY)


@pytest.fixture
def world(make_user):
    branch = Branch.objects.create(name="Сараев")
    direction = Direction.objects.create(name="IELTS")
    level = Level.objects.create(direction=direction, name="Pre")
    room = Room.objects.create(branch=branch, name="101", capacity=12)
    teacher = make_user("aysulu", Role.TEACHER, first_name="Aysulu")
    manager = make_user("mgr", Role.MANAGER, first_name="Dilnoza")
    other_manager = make_user("mgr2", Role.MANAGER, first_name="Nodira")
    counter = iter(range(1, 10_000))

    def group(*, hour=9, manager=manager, open_month=True, **fields):
        values = {
            "direction": direction,
            "level": level,
            "teacher": teacher,
            "room": room,
            "weekdays": MWF,
            "start_time": datetime.time(hour, 0),
            "duration_minutes": 60,
            "start_date": SEPTEMBER,
            "end_date": D(2026, 12, 31),
            "capacity": 12,
            "monthly_price": 690_000,
            "status": GroupStatus.ACTIVE,
            "responsible_manager": manager,
        }
        values.update(fields)
        saved = save_group(Group(**values), by=manager)
        if open_month:
            attendance.open_month(saved, year=2026, month=9, by=manager)
        return saved

    def enrol(grp, last="Иванов"):
        student = Student.objects.create(last_name=last, first_name="Тимур")
        return enroll(
            student,
            grp,
            contract_number=f"LS-{next(counter)}",
            start_date=D(2026, 9, 2),
            by=manager,
        )

    def mark(enrollment, *statuses):
        """Marks ``enrollment`` on the group's September lessons, in date order."""
        lessons = list(Lesson.objects.filter(group=enrollment.group).order_by("date"))
        for lesson, status in zip(lessons, statuses, strict=False):
            attendance.set_attendance(lesson, enrollment, status=status, by=manager)

    def charge(enrollment):
        return billing.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=manager)

    return {
        "manager": manager,
        "other_manager": other_manager,
        "teacher": teacher,
        "supporter": make_user("sup", Role.SUPPORTER),
        "admin": make_user("boss", Role.ADMIN),
        "group": group,
        "enrol": enrol,
        "mark": mark,
        "charge": charge,
    }


def rows(world, user=None, *, everyone=False):
    """Rows as the view builds them: ``wants_all_groups`` decides «everyone»."""
    user = user or world["manager"]
    return my_groups_rows(user, today=TODAY, everyone=wants_all_groups(user, everyone))


def row_of(world, group, **kwargs):
    return next(r for r in rows(world, **kwargs) if r.group.pk == group.pk)


# --- columns ----------------------------------------------------------------------


def test_seats_and_full_badge(world):
    grp = world["group"](capacity=2)
    world["enrol"](grp)
    assert row_of(world, grp).seats == "1/2"
    assert not row_of(world, grp).is_full
    world["enrol"](grp, "Петров")
    assert row_of(world, grp).seats == "2/2"
    assert row_of(world, grp).is_full


def test_debtors_count_students_with_negative_balance_only(world):
    grp = world["group"]()
    debtor = world["enrol"](grp, "Должников")
    paid = world["enrol"](grp, "Заплатил")
    world["enrol"](grp, "Безначислений")
    world["charge"](debtor)
    world["charge"](paid)
    billing.register_payment(
        paid.student,
        amount=690_000,
        paid_on=TODAY,
        method=PaymentMethod.CASH,
        by=world["manager"],
    )
    assert row_of(world, grp).debtors == 1


def test_debtor_who_left_the_group_is_not_counted(world):
    grp = world["group"]()
    enrollment = world["enrol"](grp)
    world["charge"](enrollment)
    leave(enrollment, end_date=D(2026, 9, 28), left_reason="moved", by=world["manager"])
    assert row_of(world, grp).debtors == 0


def test_debtor_balance_is_the_whole_balance_across_groups(world):
    first, second = world["group"](hour=9), world["group"](hour=11)
    student = Student.objects.create(last_name="Двойной", first_name="Тимур")
    manager = world["manager"]
    one = enroll(student, first, contract_number="LS-A1", start_date=D(2026, 9, 2), by=manager)
    enroll(student, second, contract_number="LS-A2", start_date=D(2026, 9, 2), by=manager)
    world["charge"](one)
    assert row_of(world, first).debtors == 1
    assert row_of(world, second).debtors == 1
    billing.register_payment(
        student, amount=690_000, paid_on=TODAY, method=PaymentMethod.CASH, by=manager
    )
    # Paid in full: not a debtor in either group.
    assert row_of(world, first).debtors == 0
    assert row_of(world, second).debtors == 0


def test_absences_in_a_row_use_the_last_two_marks(world):
    grp = world["group"]()
    both = world["enrol"](grp, "Подряд")
    world["mark"](both, ABSENT, EXCUSED)
    broken = world["enrol"](grp, "Прервал")
    world["mark"](broken, ABSENT, ABSENT, PRESENT)
    recent = world["enrol"](grp, "Недавно")
    world["mark"](recent, PRESENT, ABSENT, ABSENT)
    single = world["enrol"](grp, "Один")
    world["mark"](single, ABSENT)
    gone = world["enrol"](grp, "Ушёл")
    world["mark"](gone, ABSENT, ABSENT)
    leave(gone, end_date=D(2026, 9, 28), left_reason="moved", by=world["manager"])
    assert row_of(world, grp).absences_in_a_row_count == 2


def test_absences_follow_the_day_a_rescheduled_lesson_took_place(world):
    grp = world["group"]()
    enrollment = world["enrol"](grp)
    first = Lesson.objects.filter(group=grp).order_by("date").first()
    attendance.reschedule_lesson(first, rescheduled_to_date=D(2026, 9, 29), by=world["manager"])
    lessons = {lesson.date: lesson for lesson in Lesson.objects.filter(group=grp)}
    # The lesson of 02.09 now takes place on 29.09: it is the student's latest.
    marks = ((D(2026, 9, 2), ABSENT), (D(2026, 9, 4), PRESENT), (D(2026, 9, 7), ABSENT))
    for day, status in marks:
        attendance.set_attendance(lessons[day], enrollment, status=status, by=world["manager"])
    # Latest two by the day they took place: 29.09 (absent) and 07.09 (absent).
    assert row_of(world, grp).absences_in_a_row_count == 1


def test_month_not_opened(world):
    opened = world["group"](hour=9)
    unopened = world["group"](hour=11, open_month=False)
    assert not row_of(world, opened).month_unopened
    assert row_of(world, unopened).month_unopened


def test_month_not_flagged_for_a_course_outside_the_month(world):
    later = world["group"](open_month=False, start_date=D(2026, 10, 5))
    earlier = world["group"](
        hour=11, open_month=False, start_date=D(2026, 6, 1), end_date=D(2026, 8, 31)
    )
    assert not row_of(world, later).month_unopened
    assert not row_of(world, earlier).month_unopened


def test_unsigned_contracts_count_enrollments_without_a_signed_contract(world):
    grp = world["group"]()
    assert row_of(world, grp).unsigned_contracts == 0
    world["enrol"](grp)
    assert row_of(world, grp).unsigned_contracts == 1


# --- who sees which groups ----------------------------------------------------------


def test_manager_sees_own_running_groups_only(world):
    mine = world["group"](hour=9)
    other = world["group"](hour=11, manager=world["other_manager"])
    finished = world["group"](hour=13, status=GroupStatus.FINISHED)
    archived = world["group"](hour=15)
    archived.archive(by=world["manager"])
    assert {r.group.pk for r in rows(world)} == {mine.pk}
    everyone = {r.group.pk for r in rows(world, everyone=True)}
    assert everyone == {mine.pk, other.pk}
    assert finished.pk not in everyone
    assert archived.pk not in everyone


def test_admin_sees_all_groups_by_default(world):
    mine = world["group"](hour=9)
    other = world["group"](hour=11, manager=world["other_manager"])
    assert {r.group.pk for r in rows(world, world["admin"])} == {mine.pk, other.pk}
    assert wants_all_groups(world["admin"], False)
    assert not wants_all_groups(world["manager"], False)
    assert wants_all_groups(world["manager"], True)


def test_page_for_manager_and_toggle(client, world):
    world["group"](hour=9)
    other = world["group"](hour=11, manager=world["other_manager"])
    client.force_login(world["manager"])
    own = client.get(reverse("dashboard:home")).content.decode()
    assert other.name not in own
    assert TOGGLE in own
    everyone = client.get(reverse("dashboard:home"), {"all": "1"}).content.decode()
    assert other.name in everyone
    assert TOGGLE not in everyone


def test_page_for_admin_has_everything_and_no_toggle(client, world):
    other = world["group"](hour=11, manager=world["other_manager"])
    client.force_login(world["admin"])
    content = client.get(reverse("dashboard:home")).content.decode()
    assert other.name in content
    assert TOGGLE not in content


def test_manager_without_groups_sees_an_empty_state(client, world):
    client.force_login(world["other_manager"])
    response = client.get(reverse("dashboard:home"))
    assert response.status_code == 200
    assert 'class="sheet"' not in response.content.decode()


# --- roles and money -------------------------------------------------------------------


@pytest.mark.parametrize("user_key", ["teacher", "supporter"])
def test_teacher_and_supporter_keep_the_plain_home_page_without_money(client, world, user_key):
    """No «My groups» table and no money; a teacher sees only their own groups
    (the lessons-today panel), a supporter none."""
    grp = world["group"]()
    world["charge"](world["enrol"](grp))
    client.force_login(world[user_key])
    response = client.get(reverse("dashboard:home"), {"all": "1"})
    content = response.content.decode()
    assert response.status_code == 200
    assert 'id="my-groups-title"' not in content
    assert (grp.name in content) == (user_key == "teacher" and grp.teacher == world["teacher"])
    assert "Должники" not in content
    assert "Долги" not in content
    assert "690" not in content
    assert my_groups_rows(world[user_key], today=TODAY, everyone=True) == []


def test_manager_and_admin_see_the_debtors_column(client, world):
    grp = world["group"]()
    world["charge"](world["enrol"](grp))
    for key in ("manager", "admin"):
        client.force_login(world[key])
        content = client.get(reverse("dashboard:home")).content.decode()
        assert "Должники" in content
        assert grp.name in content
        assert row_of(world, grp, user=world[key]).debtors == 1


# --- queries ---------------------------------------------------------------------------


def _page_queries(client, user):
    client.force_login(user)
    with CaptureQueriesContext(connection) as queries:
        response = client.get(reverse("dashboard:home"), {"all": "1"})
    assert response.status_code == 200
    return len(queries)


def test_query_count_does_not_grow_with_groups(client, world):
    first = world["group"](hour=8)
    enrollment = world["enrol"](first)
    world["charge"](enrollment)
    world["mark"](enrollment, ABSENT, ABSENT)
    one = _page_queries(client, world["manager"])

    for hour in (10, 12, 14, 16, 18):
        grp = world["group"](hour=hour)
        for last in ("А", "Б"):
            enr = world["enrol"](grp, last)
            world["charge"](enr)
            world["mark"](enr, ABSENT, EXCUSED)
    many = _page_queries(client, world["manager"])

    assert len(rows(world, everyone=True)) == 6
    assert many == one


# --- review 07b, round 1 ---------------------------------------------------------------


def _lesson(grp, day):
    return Lesson.objects.get(group=grp, date=day)


def test_cancelling_the_latest_present_mark_exposes_the_absences_before_it_S7b_01(world):
    grp = world["group"]()
    enrollment = world["enrol"](grp)
    world["mark"](enrollment, ABSENT, ABSENT, PRESENT)
    attendance.cancel_lesson(_lesson(grp, D(2026, 9, 7)), by=world["manager"])
    assert row_of(world, grp).absences_in_a_row_count == 1


def test_same_day_lessons_are_ordered_by_their_time_S7b_01(world):
    """A lesson moved onto 07.09 at 07:00 is earlier than the 09:00 lesson of that day."""
    grp = world["group"]()
    enrollment = world["enrol"](grp)
    early = _lesson(grp, D(2026, 9, 9))
    Lesson.objects.filter(pk=early.pk).update(
        status="rescheduled",
        rescheduled_to_date=D(2026, 9, 7),
        rescheduled_to_time=datetime.time(7, 0),
    )
    marks = (
        (D(2026, 9, 7), ABSENT),  # 09:00
        (D(2026, 9, 9), PRESENT),  # now 07.09 07:00, created later than the 09:00 lesson
        (D(2026, 9, 11), ABSENT),
    )
    for day, status in marks:
        attendance.set_attendance(_lesson(grp, day), enrollment, status=status, by=world["manager"])
    # Latest two: 11.09 and the 09:00 lesson of 07.09, both absent. Ordering the
    # tie by lesson id instead of time would pick the 07:00 «present» mark.
    assert row_of(world, grp).absences_in_a_row_count == 1


def test_archived_lesson_with_marks_is_ignored_S7b_01(world):
    grp = world["group"]()
    enrollment = world["enrol"](grp)
    world["mark"](enrollment, ABSENT, ABSENT, PRESENT)
    assert row_of(world, grp).absences_in_a_row_count == 0
    assert _lesson(grp, D(2026, 9, 7)).archive(by=world["manager"])
    assert row_of(world, grp).absences_in_a_row_count == 1


def test_course_ending_on_the_first_and_starting_on_the_last_day_are_flagged_S7b_02(world):
    ends_on_first = world["group"](
        hour=9, open_month=False, start_date=D(2026, 8, 3), end_date=D(2026, 9, 1)
    )
    starts_on_last = world["group"](
        hour=11, open_month=False, start_date=D(2026, 9, 30), end_date=D(2026, 12, 31)
    )
    ended_before = world["group"](
        hour=13, open_month=False, start_date=D(2026, 6, 1), end_date=D(2026, 8, 31)
    )
    starts_after = world["group"](hour=15, open_month=False, start_date=D(2026, 10, 1))
    assert row_of(world, ends_on_first).month_unopened
    assert row_of(world, starts_on_last).month_unopened
    assert not row_of(world, ended_before).month_unopened
    assert not row_of(world, starts_after).month_unopened


def test_month_with_only_cancelled_lessons_counts_as_opened_S7b_02(world):
    grp = world["group"]()
    for lesson in Lesson.objects.filter(group=grp):
        attendance.cancel_lesson(lesson, by=world["manager"])
    assert not row_of(world, grp).month_unopened


def test_archived_lessons_do_not_open_the_month_S7b_02(world):
    grp = world["group"]()
    for lesson in Lesson.objects.filter(group=grp):
        lesson.archive(by=world["manager"])
    assert row_of(world, grp).month_unopened


def _h1(content):
    """The «My groups» / «All groups» title (an h2 under the greeting)."""
    return re.search(r'<h2 id="my-groups-title"[^>]*>\s*(.*?)\s*</h2>', content, re.S).group(1)


def test_title_switches_between_my_groups_and_all_groups_S7b_03(client, world):
    world["group"]()
    client.force_login(world["manager"])
    assert _h1(client.get(reverse("dashboard:home")).content.decode()) == "Мои группы"
    assert _h1(client.get(reverse("dashboard:home"), {"all": "1"}).content.decode()) == "Все группы"
    client.force_login(world["admin"])
    assert _h1(client.get(reverse("dashboard:home")).content.decode()) == "Все группы"


def test_empty_state_texts_S7b_03(client, world):
    client.force_login(world["other_manager"])
    content = client.get(reverse("dashboard:home")).content.decode()
    assert "Вы не ведёте ни одной группы в работе." in content
    content = client.get(reverse("dashboard:home"), {"all": "1"}).content.decode()
    assert "Нет групп в работе." in content
    client.force_login(world["admin"])
    content = client.get(reverse("dashboard:home")).content.decode()
    assert "Нет групп в работе." in content
    assert "Вы не ведёте" not in content


def test_contracts_column_counts_unsigned_enrollments_S7b_06(client, world):
    world["enrol"](world["group"]())
    client.force_login(world["manager"])
    content = client.get(reverse("dashboard:home")).content.decode()
    assert "Договоры без подписи" in content
    assert "Появится с договорами" not in content


def test_badges_link_to_where_the_problem_is_fixed_and_needs_action_is_amber(client, world):
    grp = world["group"]()
    world["charge"](world["enrol"](grp))
    unopened = world["group"](hour=11, open_month=False)
    client.force_login(world["manager"])
    content = client.get(reverse("dashboard:home")).content.decode()
    # Debt stays red and opens the debtors list filtered to the group.
    debtors = reverse("billing:debtor_list", query={"group": grp.pk})
    assert f'href="{debtors}" class="badge badge-alert">1</a>' in content
    # «Not opened» is something to do, not an alarm: amber, to the sheet that opens it.
    sheet = reverse("attendance:group_attendance", args=[unopened.pk])
    assert f'href="{sheet}" class="badge badge-warning">' in content
    # No contracts list to send the manager to: an amber pill, not a link.
    assert '<span class="badge badge-warning">1</span>' in content
