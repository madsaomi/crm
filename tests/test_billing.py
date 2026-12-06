"""Money (apps.billing): the calculation rule, charges, discounts, recalculation,
payments and balance, debtors, access by role, leaks and query counts.

September 2026, Mon/Wed/Fri: 13 class days; the first 12 (02.09–28.09) are
billable, 30.09 is «extra» (``apps.attendance.billing``, Q-04).
"""

import datetime

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.accounts.roles import Role
from apps.attendance import services as attendance
from apps.attendance.models import Lesson
from apps.billing import links, services
from apps.billing.balances import student_balance, with_balance
from apps.billing.calculation import (
    DiscountTerms,
    billable_count,
    month_amount,
    round_thousands,
)
from apps.billing.card_regions import group_billing_region, student_billing_region
from apps.billing.discounts import family_discount_notice, qualifies_for_family_discount
from apps.billing.models import Charge, Discount, DiscountKind, Payment, PaymentMethod
from apps.billing.policy import history_withheld_fields
from apps.billing.tables import group_charges_table
from apps.catalog.models import Branch, Direction, Level, Room
from apps.core.money import format_sum
from apps.core.versions import record_version
from apps.groups.models import Group
from apps.groups.services import enroll, leave, save_group, transfer
from apps.groups.weekdays import MWF, TTS
from apps.students.models import Contact, ContactKind, Family, Student
from apps.ui.history import history_entries

D = datetime.date
T = datetime.time
SEPTEMBER = D(2026, 9, 1)
OCTOBER = D(2026, 10, 1)
PRICE = 690_000
# The 12 billable lessons of September (Mon/Wed/Fri), then the extra one.
SEPT_LESSONS = [D(2026, 9, d) for d in (2, 4, 7, 9, 11, 14, 16, 18, 21, 23, 25, 28)]
EXTRA_LESSON = D(2026, 9, 30)
MORNING = T(9, 0)


# --- fixtures -------------------------------------------------------------------


@pytest.fixture
def world(make_user):
    branch = Branch.objects.create(name="Сараев")
    other_branch = Branch.objects.create(name="Чиланзар")
    direction = Direction.objects.create(name="IELTS")
    level = Level.objects.create(direction=direction, name="Pre")
    room = Room.objects.create(branch=branch, name="101", capacity=12)
    far_room = Room.objects.create(branch=other_branch, name="201", capacity=12)
    teacher = make_user("aysulu", Role.TEACHER, first_name="Aysulu")
    other_teacher = make_user("bekzod", Role.TEACHER, first_name="Bekzod")
    manager = make_user("mgr", Role.MANAGER, first_name="Dilnoza")
    supporter = make_user("sup", Role.SUPPORTER, first_name="Malika")
    admin = make_user("boss", Role.ADMIN)

    def make_group(*, teacher=teacher, room=room, weekdays=MWF, start_time=MORNING, price=PRICE):
        group = Group(
            direction=direction,
            level=level,
            teacher=teacher,
            room=room,
            weekdays=weekdays,
            start_time=start_time,
            duration_minutes=90,
            start_date=D(2026, 9, 1),
            end_date=D(2026, 12, 31),
            capacity=12,
            monthly_price=price,
        )
        return save_group(group, by=manager)

    group = make_group()
    attendance.open_month(group, year=2026, month=9, by=manager)

    def student(last="Иванов", *, studied_before=True, family=None):
        return Student.objects.create(
            last_name=last, first_name="Тимур", studied_before=studied_before, family=family
        )

    counter = iter(range(100, 1000))

    def enrol(who, group=group, start=SEPT_LESSONS[0]):
        return enroll(
            who, group, contract_number=f"LS-{next(counter)}", start_date=start, by=manager
        )

    return {
        "branch": branch,
        "other_branch": other_branch,
        "room": room,
        "far_room": far_room,
        "teacher": teacher,
        "other_teacher": other_teacher,
        "manager": manager,
        "supporter": supporter,
        "admin": admin,
        "group": group,
        "make_group": make_group,
        "student": student,
        "enrol": enrol,
    }


def charge_of(enrollment, month=SEPTEMBER):
    return Charge.objects.get(enrollment=enrollment, billing_month=month)


def test_charge_month_locks_in_the_project_order(world, locked_models):
    locked_models.clear()

    services.charge_month(world["group"], billing_month=SEPTEMBER, by=world["manager"])

    locked_models.assert_in_order()


def charge_one(world, start, *, studied_before=True, last="Иванов"):
    enrollment = world["enrol"](world["student"](last, studied_before=studied_before), start=start)
    return services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=world["manager"])


# --- the rule without a database -----------------------------------------------


@pytest.mark.parametrize(
    ("amount", "rounded"),
    [
        (402_500, 400_000),  # SPEC §5.8: 690 / 12 × 7
        (404_000, 400_000),
        (405_000, 405_000),
        (406_000, 410_000),
        (405_500, 405_000),  # ASSUMPTION(Q-02)
        (409_999, 410_000),
        (400_000, 400_000),
        (690_000, 690_000),
        (999, 0),
        (0, 0),
    ],
)
def test_rounding_follows_spec_examples_S7_CA_13(amount, rounded):
    """Through the working path: a full month at ``amount`` is ``amount`` rounded."""
    assert month_amount(amount, 12) == rounded


@pytest.mark.parametrize(
    ("thousands", "rounded"), [(400, 400_000), (404, 400_000), (405, 405_000), (406, 410_000)]
)
def test_round_thousands(thousands, rounded):
    assert round_thousands(thousands) == rounded


def test_partial_month_rounds_the_spec_example_and_q02():
    assert month_amount(690_000, 7) == 400_000  # 402 500
    assert month_amount(811_000, 6) == 405_000  # 405 500 → 405 (Q-02)


def test_spec_example_690_over_12_times_7():
    assert month_amount(PRICE, 7) == 400_000


@pytest.mark.parametrize(
    ("passed", "trial", "lessons"),
    [(0, False, 12), (0, True, 11), (5, False, 7), (4, True, 7), (12, False, 0), (12, True, 0)],
)
def test_billable_count(passed, trial, lessons):
    assert billable_count(passed=passed, trial=trial) == lessons


@pytest.mark.parametrize(
    ("capacity", "passed", "trial", "lessons"),
    [(7, 0, False, 7), (7, 2, False, 5), (7, 0, True, 6), (7, 5, True, 1), (7, 8, False, 0)],
)
def test_billable_count_respects_the_months_capacity(capacity, passed, trial, lessons):
    """Q-13: N = max(0, capacity − passed − trial), where capacity ≤ 12."""
    assert billable_count(passed=passed, trial=trial, capacity=capacity) == lessons


def test_month_capacity_counts_schedule_slots_capped_at_12():
    from apps.attendance.billing import month_capacity

    full = Group(weekdays=MWF, start_date=D(2026, 9, 1), end_date=D(2026, 12, 31))
    assert month_capacity(full, 2026, 9) == 12  # 13 MWF days, capped
    short = Group(weekdays=MWF, start_date=D(2026, 9, 15), end_date=D(2026, 12, 31))
    assert month_capacity(short, 2026, 9) == 7
    ending = Group(weekdays=MWF, start_date=D(2026, 9, 1), end_date=D(2026, 9, 18))
    assert month_capacity(ending, 2026, 9) == 8


@pytest.mark.parametrize(
    ("price", "lessons", "amount"),
    [
        (285_000, 4, 95_000),
        (255_000, 4, 85_000),
        (1_620_000, 7, 945_000),
        (225_000, 4, 75_000),
        (165_000, 4, 55_000),
    ],
)
def test_month_amount_does_not_lose_a_thousand_S7_OOD_01(price, lessons, amount):
    """Dividing by 12 first gave 94 999.99… → 90 000 (S7-OOD-01, S7-CA-01)."""
    assert month_amount(price, lessons) == amount


def test_month_amount_exact_with_discounts_S7_OOD_01():
    assert month_amount(285_000, 4, DiscountTerms(fixed_price=285_000)) == 95_000
    assert month_amount(300_000, 4, DiscountTerms(percent=5)) == 95_000  # 95 000 exactly


def test_full_month_is_the_price():
    assert month_amount(PRICE, 12) == PRICE


@pytest.mark.parametrize(
    ("terms", "lessons", "amount"),
    [
        (DiscountTerms(percent=15), 12, 590_000),  # 586 500 → 586 → 590
        (DiscountTerms(percent=20), 12, 550_000),  # 552 000 → 550
        (DiscountTerms(percent=10), 7, 360_000),  # 402 500 × 0.9 = 362 250 → 360
        (DiscountTerms(fixed_price=500_000), 12, 500_000),
        # ASSUMPTION(Q-10): a fixed price is per month, divided in a first month.
        (DiscountTerms(fixed_price=500_000), 7, 290_000),  # 291 666.67 → 291 → 290
        (DiscountTerms(percent=100), 12, 0),
    ],
)
def test_discount_applies_before_rounding(terms, lessons, amount):
    assert month_amount(PRICE, lessons, terms) == amount


# --- charges --------------------------------------------------------------------


def test_returning_student_full_month(world):
    charge = charge_one(world, SEPT_LESSONS[0])
    assert (charge.lessons, charge.trial, charge.amount) == (12, False, PRICE)
    assert charge.base_price == PRICE and charge.calculated_amount == PRICE


def test_new_student_first_lesson_is_a_trial(world):
    charge = charge_one(world, SEPT_LESSONS[0], studied_before=False)
    assert (charge.lessons, charge.trial) == (11, True)
    assert charge.amount == 630_000  # 632 500 → 630 000


def test_spec_example_returning_student_after_fifth_lesson(world):
    """Came after the 5th lesson, studied before: 12 − 5 = 7 lessons."""
    charge = charge_one(world, SEPT_LESSONS[5])
    assert (charge.lessons, charge.trial, charge.amount) == (7, False, 400_000)


def test_spec_example_new_student_on_fifth_lesson(world):
    """Came to the 5th lesson, new: the 5th is the trial, pays 6–12 (7 lessons)."""
    charge = charge_one(world, SEPT_LESSONS[4], studied_before=False)
    assert (charge.lessons, charge.trial, charge.amount) == (7, True, 400_000)


def test_lesson_on_the_start_day_is_not_passed(world):
    charge = charge_one(world, SEPT_LESSONS[2])
    assert charge.lessons == 10


def test_start_between_lessons_counts_lessons_before(world):
    charge = charge_one(world, D(2026, 9, 8))  # Tue, after the 3rd lesson
    assert charge.lessons == 9


def test_thirteenth_lesson_is_not_charged(world):
    """A student whose first lesson is the extra 13th is not charged in September."""
    enrollment = world["enrol"](world["student"](), start=EXTRA_LESSON)
    run = services.charge_month(world["group"], billing_month=SEPTEMBER, by=world["manager"])
    assert run.created == []
    with pytest.raises(ValidationError) as error:
        services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=world["manager"])
    assert "billing_month" in error.value.message_dict


def test_thirteenth_lesson_student_has_no_trial_next_month(world):
    enrollment = world["enrol"](world["student"](studied_before=False), start=EXTRA_LESSON)
    attendance.open_month(world["group"], year=2026, month=10, by=world["manager"])
    charge = services.charge_enrollment(enrollment, billing_month=OCTOBER, by=world["manager"])
    assert (charge.lessons, charge.trial) == (12, False)


def test_cancelled_first_lesson_keeps_the_trial(world):
    """The first month is the calendar month of the start, not the first billable lesson."""
    lesson = Lesson.objects.get(group=world["group"], date=SEPT_LESSONS[0])
    attendance.cancel_lesson(lesson, by=world["manager"])
    charge = charge_one(world, SEPT_LESSONS[0], studied_before=False)
    assert (charge.lessons, charge.trial, charge.amount) == (11, True, 630_000)


def test_start_on_a_day_without_lesson_before_the_first_keeps_the_trial(world):
    charge = charge_one(world, D(2026, 9, 1), studied_before=False)  # Tue, course start
    assert (charge.lessons, charge.trial) == (11, True)


def test_transfer_from_the_first_of_the_month_is_left_for_the_manager(world):
    manager = world["manager"]
    other = world["make_group"](weekdays=TTS, start_time=T(14, 0))
    attendance.open_month(other, year=2026, month=10, by=manager)
    old = world["enrol"](world["student"]())
    new = transfer(old, other, start_date=OCTOBER, by=manager)  # Thu: other's first lesson
    run = services.charge_month(other, billing_month=OCTOBER, by=manager)
    assert run.transfers == [new]


def test_zero_charge_when_trial_is_the_last_billable_lesson(world):
    charge = charge_one(world, SEPT_LESSONS[-1], studied_before=False)
    assert (charge.lessons, charge.trial, charge.amount) == (0, True, 0)


def test_cancelled_lesson_is_not_counted_as_passed(world):
    """ASSUMPTION(Q-05): a cancelled lesson frees its place; the 13th becomes billable."""
    lesson = Lesson.objects.get(group=world["group"], date=SEPT_LESSONS[2])
    attendance.cancel_lesson(lesson, by=world["manager"])
    charge = charge_one(world, SEPT_LESSONS[5])
    assert charge.lessons == 8  # 4 billable lessons passed, not 5
    assert charge.amount == 460_000


def test_lesson_moved_across_the_month_stays_in_its_billing_month(world):
    """ASSUMPTION(Q-05): the 28.09 lesson moved to 01.10 is ranked by its new day
    within September's billing month, so 30.09 becomes billable."""
    lesson = Lesson.objects.get(group=world["group"], date=SEPT_LESSONS[-1])
    attendance.reschedule_lesson(lesson, rescheduled_to_date=D(2026, 10, 1), by=world["manager"])
    charge = charge_one(world, EXTRA_LESSON)
    assert (charge.lessons, charge.amount) == (1, 60_000)  # 57 500 → 60 000


def test_month_not_open_is_refused(world):
    enrollment = world["enrol"](world["student"]())
    with pytest.raises(ValidationError) as error:
        services.charge_enrollment(enrollment, billing_month=OCTOBER, by=world["manager"])
    assert "billing_month" in error.value.message_dict
    with pytest.raises(ValidationError):
        services.charge_month(world["group"], billing_month=OCTOBER, by=world["manager"])


def test_next_month_is_full_price_without_trial(world):
    enrollment = world["enrol"](world["student"](studied_before=False), start=SEPT_LESSONS[4])
    attendance.open_month(world["group"], year=2026, month=10, by=world["manager"])
    charge = services.charge_enrollment(enrollment, billing_month=OCTOBER, by=world["manager"])
    assert (charge.lessons, charge.trial, charge.amount) == (12, False, PRICE)


# --- Q-13: a course's first or last month pays for what it actually has -------


def course_group(world, *, start, end):
    """A group whose course runs ``start``..``end`` (MWF, 09:00), away from the
    main group's room and teacher, so the weekly schedule does not clash."""
    return save_group(
        Group(
            direction=world["group"].direction,
            level=world["group"].level,
            teacher=world["other_teacher"],
            room=world["far_room"],
            weekdays=MWF,
            start_time=MORNING,
            duration_minutes=90,
            start_date=start,
            end_date=end,
            capacity=12,
            monthly_price=PRICE,
        ),
        by=world["manager"],
    )


def test_course_starting_mid_month_charges_its_schedule_capacity(world):
    """Q-13: a course starting 15.09 (MWF) has 7 slots in September; a student
    from the first lesson pays 7/12 of the month, not the full 12."""
    group = course_group(world, start=D(2026, 9, 15), end=D(2026, 12, 31))
    attendance.open_month(group, year=2026, month=9, by=world["manager"])
    enrollment = enroll(
        world["student"](),
        group,
        contract_number="LS-Q13-1",
        start_date=D(2026, 9, 16),
        by=world["manager"],
    )
    charge = services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=world["manager"])
    assert (charge.lessons, charge.amount) == (7, 400_000)  # 402 500 → 400 000


def test_course_starting_mid_month_subtracts_passed_lessons(world):
    """Q-13: a student joining 21.09 skips the two slots before (16.09, 18.09)."""
    group = course_group(world, start=D(2026, 9, 15), end=D(2026, 12, 31))
    attendance.open_month(group, year=2026, month=9, by=world["manager"])
    enrollment = enroll(
        world["student"](),
        group,
        contract_number="LS-Q13-2",
        start_date=D(2026, 9, 21),
        by=world["manager"],
    )
    charge = services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=world["manager"])
    assert (charge.lessons, charge.amount) == (5, 290_000)  # 287 500 → 290 000


def test_course_starting_mid_month_with_trial(world):
    """Q-13: the trial still takes one lesson off a short first month."""
    group = course_group(world, start=D(2026, 9, 15), end=D(2026, 12, 31))
    attendance.open_month(group, year=2026, month=9, by=world["manager"])
    enrollment = enroll(
        world["student"](studied_before=False),
        group,
        contract_number="LS-Q13-3",
        start_date=D(2026, 9, 16),
        by=world["manager"],
    )
    charge = services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=world["manager"])
    assert (charge.lessons, charge.trial, charge.amount) == (6, True, 345_000)


def test_cancelled_lesson_in_a_short_month_does_not_shrink_it(world):
    """Q-13: the month is sized by the schedule, not the lessons left standing."""
    group = course_group(world, start=D(2026, 9, 15), end=D(2026, 12, 31))
    attendance.open_month(group, year=2026, month=9, by=world["manager"])
    attendance.cancel_lesson(
        Lesson.objects.get(group=group, date=D(2026, 9, 16)), by=world["manager"]
    )
    enrollment = enroll(
        world["student"](),
        group,
        contract_number="LS-Q13-4",
        start_date=D(2026, 9, 16),
        by=world["manager"],
    )
    charge = services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=world["manager"])
    assert (charge.lessons, charge.amount) == (7, 400_000)


def test_course_ending_mid_month_charges_its_schedule_capacity(world):
    """Q-13: the same capacity counts for the month the course ends in."""
    group = course_group(world, start=D(2026, 9, 1), end=D(2026, 9, 18))
    attendance.open_month(group, year=2026, month=9, by=world["manager"])
    enrollment = enroll(
        world["student"](),
        group,
        contract_number="LS-Q13-5",
        start_date=D(2026, 9, 2),
        by=world["manager"],
    )
    charge = services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=world["manager"])
    assert (charge.lessons, charge.amount) == (8, 460_000)


def test_fixed_price_discount_scales_with_a_short_month(world):
    """Q-13 + Q-10: a fixed price is the month's price, divided in a short month."""
    group = course_group(world, start=D(2026, 9, 15), end=D(2026, 12, 31))
    attendance.open_month(group, year=2026, month=9, by=world["manager"])
    enrollment = enroll(
        world["student"](),
        group,
        contract_number="LS-Q13-6",
        start_date=D(2026, 9, 16),
        by=world["manager"],
    )
    services.set_discount(
        enrollment,
        kind=DiscountKind.FIXED_PRICE,
        fixed_price=600_000,
        reason="тест",
        by=world["manager"],
    )
    charge = services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=world["manager"])
    assert (charge.lessons, charge.amount) == (7, 350_000)  # 600 000 / 12 × 7


def test_charge_month_charges_everyone_once_and_repeats_safely(world):
    manager = world["manager"]
    first = world["enrol"](world["student"]("Аа"))
    second = world["enrol"](world["student"]("Бб", studied_before=False), start=SEPT_LESSONS[4])
    run = services.charge_month(world["group"], billing_month=SEPTEMBER, by=manager)
    assert {c.enrollment_id for c in run.created} == {first.pk, second.pk}
    again = services.charge_month(world["group"], billing_month=SEPTEMBER, by=manager)
    assert again.created == [] and again.existing == 2
    assert Charge.objects.count() == 2


def test_rerun_keeps_a_manual_recalculation(world):
    manager = world["manager"]
    enrollment = world["enrol"](world["student"]())
    services.charge_month(world["group"], billing_month=SEPTEMBER, by=manager)
    services.recalculate_charge(
        charge_of(enrollment), amount=100_000, reason="Договорились", by=manager
    )
    services.charge_month(world["group"], billing_month=SEPTEMBER, by=manager)
    assert charge_of(enrollment).amount == 100_000


def test_one_charge_per_enrollment_and_month(world):
    enrollment = world["enrol"](world["student"]())
    services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=world["manager"])
    with pytest.raises(ValidationError):
        services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=world["manager"])


def test_trial_is_granted_once_for_two_enrollments_starting_together(world):
    """ASSUMPTION(Q-06): of two first enrollments on the same day, one has the trial."""
    manager = world["manager"]
    other = world["make_group"](weekdays=MWF, start_time=T(14, 0))
    attendance.open_month(other, year=2026, month=9, by=manager)
    pupil = world["student"](studied_before=False)
    a = world["enrol"](pupil)
    b = world["enrol"](pupil, group=other)
    services.charge_month(other, billing_month=SEPTEMBER, by=manager)
    services.charge_month(world["group"], billing_month=SEPTEMBER, by=manager)
    assert [charge_of(a).trial, charge_of(b).trial] == [True, False]


def test_second_course_later_has_no_trial(world):
    manager = world["manager"]
    other = world["make_group"](weekdays=TTS)
    attendance.open_month(other, year=2026, month=9, by=manager)
    pupil = world["student"](studied_before=False)
    world["enrol"](pupil)
    later = world["enrol"](pupil, group=other, start=D(2026, 9, 15))
    charge = services.charge_enrollment(later, billing_month=SEPTEMBER, by=manager)
    assert charge.trial is False


def test_studied_before_means_no_trial(world):
    assert charge_one(world, SEPT_LESSONS[0], studied_before=True).trial is False


def test_transfer_in_the_month_is_left_for_the_manager(world):
    """ASSUMPTION(Q-09): the old charge stays, the new group's first month is
    charged only explicitly, and a transfer has no trial."""
    manager = world["manager"]
    other = world["make_group"](weekdays=TTS, start_time=T(14, 0))
    attendance.open_month(other, year=2026, month=9, by=manager)
    old = world["enrol"](world["student"](studied_before=False))
    services.charge_month(world["group"], billing_month=SEPTEMBER, by=manager)
    before = charge_of(old).amount
    new = transfer(old, other, start_date=D(2026, 9, 15), by=manager)

    run = services.charge_month(other, billing_month=SEPTEMBER, by=manager)
    assert run.created == [] and run.transfers == [new]
    assert charge_of(old).amount == before

    charge = services.charge_enrollment(new, billing_month=SEPTEMBER, by=manager)
    assert charge.trial is False
    attendance.open_month(other, year=2026, month=10, by=manager)
    run = services.charge_month(other, billing_month=OCTOBER, by=manager)
    assert [c.amount for c in run.created] == [PRICE]


def test_left_mid_month_is_not_reduced(world):
    manager = world["manager"]
    enrollment = world["enrol"](world["student"]())
    leave(enrollment, end_date=D(2026, 9, 15), left_reason="Переезд", by=manager)
    run = services.charge_month(world["group"], billing_month=SEPTEMBER, by=manager)
    assert [c.amount for c in run.created] == [PRICE]


def test_archived_group_is_not_charged(world):
    group = Group.objects.create(
        direction=world["group"].direction,
        level=world["group"].level,
        teacher=world["other_teacher"],
        room=world["far_room"],
        weekdays=MWF,
        start_time=T(18, 0),
        start_date=D(2026, 9, 1),
        capacity=5,
        monthly_price=PRICE,
    )
    attendance.open_month(group, year=2026, month=9, by=world["manager"])
    group.archive(by=world["manager"])
    with pytest.raises(ValidationError) as error:
        services.charge_month(group, billing_month=SEPTEMBER, by=world["manager"])
    assert "group" in error.value.message_dict


def test_discount_is_applied_when_charging(world):
    enrollment = world["enrol"](world["student"]())
    services.set_discount(enrollment, kind=DiscountKind.STAFF_RELATIVE, by=world["manager"])
    charge = services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=world["manager"])
    assert (charge.discount_kind, charge.discount_percent, charge.amount) == (
        DiscountKind.STAFF_RELATIVE,
        20,
        550_000,
    )


# --- discounts ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "extra", "percent", "fixed"),
    [
        (DiscountKind.FAMILY, {}, 15, None),
        (DiscountKind.STAFF_RELATIVE, {}, 20, None),
        (DiscountKind.STAFF_RELATIVE, {"percent": 20}, 20, None),
        (DiscountKind.PERCENT, {"percent": 30, "reason": "Олимпиада"}, 30, None),
        (
            DiscountKind.FIXED_PRICE,
            {"fixed_price": 450_000, "reason": "Старая цена"},
            None,
            450_000,
        ),
    ],
)
def test_each_discount_kind(world, kind, extra, percent, fixed):
    enrollment = world["enrol"](world["student"]())
    discount = services.set_discount(enrollment, kind=kind, by=world["manager"], **extra)
    assert (discount.percent, discount.fixed_price) == (percent, fixed)


@pytest.mark.parametrize(
    ("kind", "extra", "field"),
    [
        (DiscountKind.PERCENT, {"reason": "x"}, "percent"),
        (DiscountKind.PERCENT, {"percent": 10}, "reason"),
        (DiscountKind.FIXED_PRICE, {"reason": "x"}, "fixed_price"),
        (DiscountKind.FIXED_PRICE, {"fixed_price": 1, "reason": "  "}, "reason"),
    ],
)
def test_other_discounts_need_their_value_and_a_reason(world, kind, extra, field):
    enrollment = world["enrol"](world["student"]())
    with pytest.raises(ValidationError) as error:
        services.set_discount(enrollment, kind=kind, by=world["manager"], **extra)
    assert field in error.value.message_dict


def test_one_discount_per_enrollment_and_its_history(world):
    manager = world["manager"]
    enrollment = world["enrol"](world["student"]())
    services.set_discount(enrollment, kind=DiscountKind.FAMILY, by=manager)
    services.set_discount(enrollment, kind=DiscountKind.STAFF_RELATIVE, by=manager)
    assert Discount.objects.filter(enrollment=enrollment).count() == 1
    discount = Discount.objects.get(enrollment=enrollment)
    with pytest.raises(ValidationError):
        Discount(enrollment=enrollment, kind=DiscountKind.FAMILY).full_clean()
    entries = history_entries(discount)
    assert len(entries) == 2
    assert entries[0].action.value == "changed"
    assert services.remove_discount(enrollment, by=manager) is True
    assert not Discount.objects.filter(enrollment=enrollment).exists()
    assert services.remove_discount(enrollment, by=manager) is False


def test_new_discount_does_not_change_existing_charges_until_recalculated(world):
    manager = world["manager"]
    enrollment = world["enrol"](world["student"]())
    charge = services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=manager)
    services.set_discount(enrollment, kind=DiscountKind.FAMILY, by=manager)
    assert charge_of(enrollment).amount == PRICE
    services.recalculate_charge(charge, amount=None, reason="Скидка 15%", by=manager)
    charge = charge_of(enrollment)
    assert (charge.amount, charge.discount_kind) == (590_000, DiscountKind.FAMILY)


def test_family_discount_hint_for_a_second_course(world):
    manager = world["manager"]
    other = world["make_group"](weekdays=TTS)
    pupil = world["student"]()
    first = world["enrol"](pupil)
    second = world["enrol"](pupil, group=other, start=D(2026, 9, 15))
    assert not qualifies_for_family_discount(first)
    assert qualifies_for_family_discount(second)
    assert family_discount_notice(second, None) == "hint"
    assert family_discount_notice(first, None) is None
    discount = services.set_discount(second, kind=DiscountKind.FAMILY, by=manager)
    assert family_discount_notice(second, discount) is None


def test_family_discount_hint_for_a_second_child_and_warning_when_first_leaves(world):
    manager = world["manager"]
    family = Family.objects.create(name="Каримовы")
    elder = world["enrol"](world["student"]("Каримов", family=family))
    younger = world["enrol"](world["student"]("Каримова", family=family), start=SEPT_LESSONS[3])
    assert family_discount_notice(younger, None) == "hint"
    discount = services.set_discount(younger, kind=DiscountKind.FAMILY, by=manager)
    leave(elder, end_date=D(2026, 9, 20), left_reason="Ушёл", by=manager)
    assert family_discount_notice(younger, discount) == "warning"


def test_unrelated_students_do_not_qualify(world):
    world["enrol"](world["student"]("Аа"))
    later = world["enrol"](world["student"]("Бб"), start=SEPT_LESSONS[3])
    assert family_discount_notice(later, None) is None


# --- recalculation --------------------------------------------------------------


def test_manual_recalculation_keeps_the_calculated_sum_and_records_history(world):
    manager = world["manager"]
    enrollment = world["enrol"](world["student"]())
    charge = services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=manager)
    services.recalculate_charge(charge, amount=500_000, reason="Болел две недели", by=manager)
    charge = charge_of(enrollment)
    assert (charge.amount, charge.calculated_amount, charge.reason) == (
        500_000,
        PRICE,
        "Болел две недели",
    )
    assert charge.is_recalculated
    latest = history_entries(charge)[0]
    assert latest.actor == manager
    changes = {c.old: c.new for c in latest.changes}
    assert changes[format_sum(PRICE)] == format_sum(500_000)
    assert "Болел две недели" in changes.values()


def test_recalculation_needs_a_reason(world):
    enrollment = world["enrol"](world["student"]())
    charge = services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=world["manager"])
    with pytest.raises(ValidationError) as error:
        services.recalculate_charge(charge, amount=1, reason=" ", by=world["manager"])
    assert "reason" in error.value.message_dict


def test_recalculation_by_rule_uses_the_current_price(world):
    manager = world["manager"]
    enrollment = world["enrol"](world["student"]())
    charge = services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=manager)
    group = world["group"]
    group.monthly_price = 720_000
    save_group(group, by=manager)
    services.recalculate_charge(charge, amount=None, reason="Новая цена", by=manager)
    assert charge_of(enrollment).amount == 720_000


# --- payments and balance -------------------------------------------------------


@pytest.mark.parametrize("method", list(PaymentMethod))
def test_every_payment_method(world, method):
    pupil = world["student"]()
    payment = services.register_payment(
        pupil, amount=100_000, paid_on=D(2026, 9, 3), method=method, by=world["manager"]
    )
    assert (payment.method, payment.received_by) == (method, world["manager"])


def test_payment_must_be_positive(world):
    with pytest.raises(ValidationError) as error:
        services.register_payment(
            world["student"](),
            amount=0,
            paid_on=D(2026, 9, 3),
            method=PaymentMethod.CASH,
            by=world["manager"],
        )
    assert "amount" in error.value.message_dict


def test_balance_is_payments_minus_charges(world):
    manager = world["manager"]
    other = world["make_group"](weekdays=TTS)
    attendance.open_month(other, year=2026, month=9, by=manager)
    pupil = world["student"]()
    a = world["enrol"](pupil)
    b = world["enrol"](pupil, group=other, start=D(2026, 9, 1))
    services.charge_enrollment(a, billing_month=SEPTEMBER, by=manager)
    services.charge_enrollment(b, billing_month=SEPTEMBER, by=manager)
    for amount in (300_000, 400_000):
        services.register_payment(
            pupil, amount=amount, paid_on=D(2026, 9, 5), method=PaymentMethod.CASH, by=manager
        )
    cancelled = services.register_payment(
        pupil, amount=999_000, paid_on=D(2026, 9, 5), method=PaymentMethod.CARD, by=manager
    )
    cancelled.archive(by=manager)
    balance = student_balance(pupil)
    assert (balance.paid, balance.charged, balance.amount) == (700_000, 2 * PRICE, -680_000)
    assert balance.is_debt
    assert with_balance(Student.objects.filter(pk=pupil.pk)).get().balance == -680_000


def test_balance_without_rows_is_zero(world):
    balance = student_balance(world["student"]())
    assert (balance.amount, balance.is_debt) == (0, False)


# --- screens and access ---------------------------------------------------------


@pytest.fixture
def billed(world):
    """One enrollment charged for September, with a payment and a discount;
    one more enrollment (``fresh``) not charged yet."""
    manager = world["manager"]
    pupil = world["student"]()
    enrollment = world["enrol"](pupil)
    charge = services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=manager)
    services.set_discount(enrollment, kind=DiscountKind.STAFF_RELATIVE, by=manager)
    payment = services.register_payment(
        pupil, amount=123_000, paid_on=D(2026, 9, 3), method=PaymentMethod.CLICK, by=manager
    )
    fresh = world["enrol"](world["student"]("Свежий"))
    return {
        **world,
        "pupil": pupil,
        "enrollment": enrollment,
        "charge": charge,
        "payment": payment,
        "fresh": fresh,
    }


def _requests(b):
    group, enrollment, charge, pupil = b["group"], b["enrollment"], b["charge"], b["pupil"]
    payment, fresh = b["payment"], b["fresh"]
    return {
        "debtors": ("get", reverse("billing:debtor_list"), {}),
        "group_charges": (
            "get",
            reverse("billing:group_charges", args=[group.pk]) + "?month=2026-09",
            {},
        ),
        "charge_month": (
            "post",
            reverse("billing:group_charge_month", args=[group.pk]),
            {"billing_month": "2026-09"},
        ),
        "charge_one": (
            "post",
            reverse("billing:enrollment_charge", args=[fresh.pk]),
            {"billing_month": "2026-09"},
        ),
        "discount_form": ("get", reverse("billing:enrollment_discount", args=[enrollment.pk]), {}),
        "discount_save": (
            "post",
            reverse("billing:enrollment_discount", args=[enrollment.pk]),
            {"kind": DiscountKind.FAMILY},
        ),
        "discount_remove": (
            "post",
            reverse("billing:enrollment_discount_remove", args=[enrollment.pk]),
            {},
        ),
        "recalc_form": ("get", reverse("billing:charge_recalculate", args=[charge.pk]), {}),
        "recalc_save": (
            "post",
            reverse("billing:charge_recalculate", args=[charge.pk]),
            {"mode": "manual", "amount": "1 000", "reason": "Тест"},
        ),
        "charge_archive_form": ("get", reverse("billing:charge_archive", args=[charge.pk]), {}),
        "charge_archive": (
            "post",
            reverse("billing:charge_archive", args=[charge.pk]),
            {"archive_reason": "Лишнее"},
        ),
        "payment_form": ("get", reverse("billing:student_payment", args=[pupil.pk]), {}),
        "payment_save": (
            "post",
            reverse("billing:student_payment", args=[pupil.pk]),
            {"amount": "50 000", "paid_on": "2026-09-04", "method": "cash"},
        ),
        "payment_archive_form": ("get", reverse("billing:payment_archive", args=[payment.pk]), {}),
        "payment_archive": (
            "post",
            reverse("billing:payment_archive", args=[payment.pk]),
            {"archive_reason": "Ошибка суммы"},
        ),
    }


def _state(b):
    """What the actions can change, to compare before and after (S7-OOD-09)."""
    discount = Discount.objects.filter(enrollment=b["enrollment"]).first()
    return (
        sorted(Charge.objects.values_list("pk", "amount")),
        sorted(Payment.objects.values_list("pk", "amount")),
        discount.kind if discount else None,
    )


READ_ONLY = {
    "debtors",
    "group_charges",
    "discount_form",
    "recalc_form",
    "charge_archive_form",
    "payment_form",
    "payment_archive_form",
}


def _check(b, action, response):
    """What each allowed action must have done (S7-OOD-09)."""
    content = response.content.decode()
    if action == "debtors":
        assert "Иванов" in content and format_sum(PRICE - 123_000) in content
    elif action == "group_charges":
        assert format_sum(PRICE) in content
    elif action in ("charge_month", "charge_one"):
        assert Charge.objects.filter(enrollment=b["fresh"]).count() == 1
    elif action in ("discount_form", "recalc_form", "payment_form"):
        assert response.status_code == 200 and "form" in response.context
    elif action in ("charge_archive_form", "payment_archive_form"):
        assert "archive_reason" in response.context["form"].fields
    elif action == "discount_save":
        assert Discount.objects.get(enrollment=b["enrollment"]).kind == DiscountKind.FAMILY
    elif action == "discount_remove":
        assert not Discount.objects.filter(enrollment=b["enrollment"]).exists()
    elif action == "recalc_save":
        assert charge_of(b["enrollment"]).amount == 1_000
    elif action == "charge_archive":
        assert Charge.all_objects.get(pk=b["charge"].pk).archive_reason == "Лишнее"
        assert not Charge.objects.filter(pk=b["charge"].pk).exists()
    elif action == "payment_save":
        assert Payment.objects.filter(student=b["pupil"]).count() == 2
    elif action == "payment_archive":
        assert not Payment.objects.filter(pk=b["payment"].pk).exists()
    else:  # pragma: no cover
        raise AssertionError(action)


ACTIONS = [
    "debtors",
    "group_charges",
    "charge_month",
    "charge_one",
    "discount_form",
    "discount_save",
    "discount_remove",
    "recalc_form",
    "recalc_save",
    "charge_archive_form",
    "charge_archive",
    "payment_form",
    "payment_save",
    "payment_archive_form",
    "payment_archive",
]


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize(
    ("role", "allowed"),
    [("admin", True), ("manager", True), ("teacher", False), ("supporter", False)],
)
def test_role_action_matrix_S7_OOD_09(client, billed, role, allowed, action):
    """Each role x each action: the result, not only the status."""
    client.force_login(billed[role])
    method, path, data = _requests(billed)[action]
    before = _state(billed)
    if allowed and action in {"discount_save", "recalc_save", "charge_archive", "payment_archive"}:
        data["record_version"] = client.get(path).context["form"].initial["record_version"]
    response = getattr(client, method)(path, data)
    if not allowed:
        assert response.status_code == 403
        assert _state(billed) == before
        return
    assert response.status_code in (200, 302), response.content[:300]
    if action in READ_ONLY:
        assert _state(billed) == before
    _check(billed, action, response)


@pytest.mark.parametrize("action", ACTIONS)
def test_anonymous_goes_to_sign_in(client, billed, action):
    method, path, data = _requests(billed)[action]
    before = _state(billed)
    response = getattr(client, method)(path, data)
    assert response.status_code == 302
    assert reverse("login") in response["Location"]
    assert _state(billed) == before


def test_manager_actions_change_data(client, billed):
    client.force_login(billed["manager"])
    requests = _requests(billed)
    for action in ("recalc_save", "payment_save", "discount_save"):
        method, path, data = requests[action]
        if action != "payment_save":
            data["record_version"] = client.get(path).context["form"].initial["record_version"]
        assert getattr(client, method)(path, data).status_code == 302
    assert charge_of(billed["enrollment"]).amount == 1_000
    assert Payment.objects.filter(student=billed["pupil"]).count() == 2
    assert Discount.objects.get(enrollment=billed["enrollment"]).kind == DiscountKind.FAMILY


@pytest.mark.parametrize("action", ["charge_one", "discount_remove", "charge_month"])
def test_htmx_posts_redirect_the_page_not_the_button(client, billed, action):
    """Row actions post with hx-post: the answer is HX-Redirect, not a 302
    whose page htmx would swap into the button."""
    client.force_login(billed["manager"])
    method, path, data = _requests(billed)[action]
    next_url = billed["pupil"].get_absolute_url()
    response = client.post(path, {**data, "next": next_url}, HTTP_HX_REQUEST="true")
    assert response.status_code == 200
    assert response["HX-Redirect"] == next_url


def test_form_errors_are_shown_next_to_fields(client, billed):
    client.force_login(billed["manager"])
    path = reverse("billing:enrollment_discount", args=[billed["enrollment"].pk])
    response = client.post(
        path,
        {
            "kind": DiscountKind.PERCENT,
            "percent": "10",
            "record_version": client.get(path).context["form"].initial["record_version"],
        },
    )
    assert response.status_code == 200
    assert response.context["form"].errors["reason"]
    path = reverse("billing:charge_recalculate", args=[billed["charge"].pk])
    response = client.post(path, {"mode": "manual", "reason": "x"})
    assert response.context["form"].errors["amount"]


def test_charge_month_from_the_card_comes_back_with_a_message(client, world):
    client.force_login(world["manager"])
    world["enrol"](world["student"]())
    group = world["group"]
    response = client.post(
        reverse("billing:group_charge_month", args=[group.pk]),
        {"billing_month": "2026-09", "next": group.get_absolute_url()},
    )
    assert response["Location"] == group.get_absolute_url()
    assert Charge.objects.count() == 1
    response = client.post(
        reverse("billing:group_charge_month", args=[group.pk]), {"billing_month": "2026-10"}
    )
    messages = [str(m) for m in response.wsgi_request._messages]
    assert any("10.2026" in m for m in messages)


def test_bad_month_is_a_400(client, billed):
    client.force_login(billed["manager"])
    response = client.get(
        reverse("billing:group_charges", args=[billed["group"].pk]) + "?month=0001-01"
    )
    assert response.status_code == 400
    response = client.post(
        reverse("billing:enrollment_charge", args=[billed["enrollment"].pk]),
        {"billing_month": "zz"},
    )
    assert response.status_code == 400


def test_group_charges_page_lists_charged_and_missing(client, billed):
    client.force_login(billed["manager"])
    later = billed["enrol"](billed["student"]("Петров"), start=SEPT_LESSONS[3])
    response = client.get(
        reverse("billing:group_charges", args=[billed["group"].pk]) + "?month=2026-09"
    )
    content = response.content.decode()
    assert format_sum(PRICE) in content
    assert reverse("billing:enrollment_charge", args=[later.pk]) in content
    assert response.context["table"].missing == 2  # «later» and the fixture's «fresh»


def test_open_another_teachers_group_is_404_for_manager_scope(client, billed):
    """Managers see every group; a missing group is a 404."""
    client.force_login(billed["manager"])
    assert client.get(reverse("billing:group_charges", args=[999_999])).status_code == 404


# --- debtors --------------------------------------------------------------------


def _debtor(world, last, *, group=None, paid=0):
    manager = world["manager"]
    pupil = world["student"](last)
    enrollment = world["enrol"](pupil, group=group or world["group"])
    services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=manager)
    if paid:
        services.register_payment(
            pupil, amount=paid, paid_on=D(2026, 9, 3), method=PaymentMethod.CASH, by=manager
        )
    return pupil


def _with_contacts(pupil):
    """Two numbers, so the list has to pick (and prefetch) the one to call."""
    Contact.objects.create(student=pupil, kind=ContactKind.FATHER, phone="901112233")
    Contact.objects.create(student=pupil, kind=ContactKind.MOTHER, phone="934856080")
    return pupil


def _debtor_names(client, query=""):
    response = client.get(reverse("billing:debtor_list") + query)
    assert response.status_code == 200
    return [row["object"].last_name for row in response.context["rows"]]


def test_debtors_list_shows_only_debts_largest_first(client, world):
    client.force_login(world["manager"])
    _debtor(world, "Мало", paid=600_000)
    _debtor(world, "Много")
    _debtor(world, "Ноль", paid=PRICE)
    _debtor(world, "Переплата", paid=PRICE + 10_000)
    assert _debtor_names(client) == ["Много", "Мало"]
    content = client.get(reverse("billing:debtor_list")).content.decode()
    assert format_sum(PRICE) in content and format_sum(90_000) in content


def test_debtors_list_highlights_the_numeric_debt(client, world):
    client.force_login(world["manager"])
    _debtor(world, "Много")

    html = client.get(reverse("billing:debtor_list")).content.decode()
    assert (
        f'<td class="sheet-num whitespace-nowrap"><span class="text-danger">'
        f"{format_sum(PRICE)}</span>" in html
    )


def test_debtors_list_links_the_number_to_call(client, world):
    """Collection calls start from the list: mother before father, tap-to-call."""
    client.force_login(world["manager"])
    _with_contacts(_debtor(world, "Много"))
    _debtor(world, "Безномера")

    html = client.get(reverse("billing:debtor_list")).content.decode()
    assert '<a href="tel:+998934856080" class="link whitespace-nowrap tabular-nums">' in html
    assert "93 485 60 80</a>" in html
    assert "90 111 22 33" not in html  # only the first number to call


def test_debtors_export_writes_the_contact_as_text(client, world):
    from io import BytesIO

    from openpyxl import load_workbook

    _with_contacts(_debtor(world, "Много"))
    client.force_login(world["admin"])

    response = client.get(reverse("billing:debtor_export"))

    assert response.status_code == 200
    book = load_workbook(BytesIO(b"".join(response.streaming_content)), read_only=True)
    cells = [str(value) for row in book.active.values for value in row if value is not None]
    book.close()
    assert any(cell.endswith(": 93 485 60 80") for cell in cells)
    assert not any("tel:" in cell for cell in cells)


def test_payments_list_formats_date_and_aligns_amount(client, world):
    manager = world["manager"]
    pupil = world["student"]("Design")
    date = D(2026, 9, 3)
    services.register_payment(
        pupil, amount=25_000, paid_on=date, method=PaymentMethod.CASH, by=manager
    )
    client.force_login(manager)

    html = client.get(reverse("billing:payment_list")).content.decode()
    assert '<td class="whitespace-nowrap">03.09.2026' in html
    assert f'<td class="whitespace-nowrap"><a href="{pupil.get_absolute_url()}"' in html
    assert '<td class="sheet-num whitespace-nowrap">25 000 ' in html


def test_payment_list_queries_do_not_grow(client, world):
    manager = world["manager"]
    services.register_payment(
        world["student"]("Первый"),
        amount=25_000,
        paid_on=D(2026, 9, 1),
        method=PaymentMethod.CASH,
        by=manager,
    )
    client.force_login(manager)
    url = reverse("billing:payment_list")

    def count():
        with CaptureQueriesContext(connection) as queries:
            assert client.get(url).status_code == 200
        return len(queries.captured_queries)

    before = count()
    for number in range(5):
        services.register_payment(
            world["student"](f"Ещё {number}"),
            amount=25_000,
            paid_on=D(2026, 9, 2),
            method=PaymentMethod.CASH,
            by=manager,
        )

    assert count() == before


def test_debtor_filters_by_branch_group_and_sum(client, world):
    manager = world["manager"]
    client.force_login(manager)
    far = world["make_group"](room=world["far_room"], teacher=world["other_teacher"])
    attendance.open_month(far, year=2026, month=9, by=manager)
    _debtor(world, "Близко", paid=600_000)
    _debtor(world, "Далеко", group=far)
    assert _debtor_names(client, f"?branch={world['other_branch'].pk}") == ["Далеко"]
    assert _debtor_names(client, f"?group={world['group'].pk}") == ["Близко"]
    assert _debtor_names(client, "?debt=500000") == ["Далеко"]
    assert _debtor_names(client, "?debt=100000") == ["Далеко"]
    assert _debtor_names(client, "?debt=3000000") == []


def test_group_filter_shows_the_whole_balance(client, world):
    """The filter chooses the student; the debt is over all their groups."""
    manager = world["manager"]
    client.force_login(manager)
    other = world["make_group"](weekdays=TTS)
    attendance.open_month(other, year=2026, month=9, by=manager)
    pupil = _debtor(world, "Двойной")
    services.charge_enrollment(
        world["enrol"](pupil, group=other, start=D(2026, 9, 1)),
        billing_month=SEPTEMBER,
        by=manager,
    )
    response = client.get(reverse("billing:debtor_list") + f"?group={other.pk}")
    rows = response.context["rows"]
    assert len(rows) == 1
    assert rows[0]["cells"][2]["value"] == format_sum(2 * PRICE)


def test_debtors_query_count_does_not_grow(client, world):
    manager = world["manager"]
    client.force_login(manager)
    other = world["make_group"](weekdays=TTS, teacher=world["other_teacher"])
    attendance.open_month(other, year=2026, month=9, by=manager)

    def count():
        with CaptureQueriesContext(connection) as queries:
            assert client.get(reverse("billing:debtor_list")).status_code == 200
        return len(queries)

    _with_contacts(_debtor(world, "Один"))
    _with_contacts(_debtor(world, "Два", group=other))
    few = count()
    for index in range(6):
        _with_contacts(_debtor(world, f"Ещё{index}", group=other if index % 2 else None))
    assert count() == few


def test_group_charges_query_count_does_not_grow(client, world):
    manager = world["manager"]
    client.force_login(manager)
    url = reverse("billing:group_charges", args=[world["group"].pk]) + "?month=2026-09"

    def count():
        with CaptureQueriesContext(connection) as queries:
            assert client.get(url).status_code == 200
        return len(queries)

    _debtor(world, "Один")
    few = count()
    for index in range(5):
        _debtor(world, f"Ещё{index}")
    assert count() == few


# --- leaks ----------------------------------------------------------------------


SECRET_SUM = 777_000  # a recalculated sum no screen shows otherwise


@pytest.fixture
def secret(billed):
    services.recalculate_charge(
        billed["charge"], amount=SECRET_SUM, reason="Секретная причина", by=billed["manager"]
    )
    return billed


def _cards(b):
    return [b["group"].get_absolute_url(), b["pupil"].get_absolute_url()]


@pytest.mark.parametrize("role", ["teacher", "supporter"])
def test_no_money_on_cards_for(client, secret, role):
    client.force_login(secret[role])
    for path in _cards(secret):
        response = client.get(path)
        assert response.status_code == 200, path
        content = response.content.decode()
        assert format_sum(SECRET_SUM) not in content
        assert format_sum(123_000) not in content
        assert "Секретная причина" not in content
        assert "group-billing" not in content and "student-billing" not in content
        assert "/charges/" not in content and "/payments/" not in content
        assert "/discount/" not in content
        subjects = " ".join(entry.subject for entry in response.context["history"])
        assert str(Charge._meta.verbose_name).capitalize() not in subjects
        assert str(Payment._meta.verbose_name).capitalize() not in subjects
        assert str(Discount._meta.verbose_name).capitalize() not in subjects


@pytest.mark.parametrize("role", ["admin", "manager"])
def test_money_on_cards_for(client, secret, role):
    """Positive control for the leak tests."""
    client.force_login(secret[role])
    group_card, student_card = (client.get(p).content.decode() for p in _cards(secret))
    # The group card shows this month's charges; September's are a click away.
    assert "group-billing" in group_card
    assert reverse("billing:group_charges", args=[secret["group"].pk]) in group_card
    assert "student-billing" in student_card
    assert format_sum(SECRET_SUM) in student_card and format_sum(123_000) in student_card
    assert "Секретная причина" in student_card


@pytest.mark.parametrize(
    ("role", "shown"), [("manager", True), ("teacher", False), ("supporter", False)]
)
def test_debtors_link_in_header_only_for_money_roles(client, secret, role, shown):
    client.force_login(secret[role])
    content = client.get(reverse("students:student_list")).content.decode()
    assert (reverse("billing:debtor_list") in content) is shown


@pytest.mark.parametrize("role", ["teacher", "supporter"])
def test_regions_and_history_fields_withheld_for(secret, role):
    user = secret[role]
    assert group_billing_region(secret["group"], user) is None
    assert student_billing_region(secret["pupil"], user) is None
    withheld = history_withheld_fields(user)
    assert {"amount", "reason"} <= withheld[Charge]
    assert {"amount", "comment"} <= withheld[Payment]
    assert {"kind", "percent", "fixed_price"} <= withheld[Discount]
    entries = history_entries(
        secret["charge"], *Payment.objects.all(), *Discount.objects.all(), withheld=withheld
    )
    shown = " ".join(f"{c.old} {c.new}" for entry in entries for c in entry.changes)
    assert format_sum(SECRET_SUM) not in shown and "Секретная причина" not in shown


def test_regions_for_manager_include_history(secret):
    region = student_billing_region(secret["pupil"], secret["manager"])
    assert history_withheld_fields(secret["manager"]) == {}
    models = {type(record) for record in region.history_records}
    assert models == {Charge, Discount, Payment}
    assert region.context["money"].balance.amount == 123_000 - SECRET_SUM


def test_student_card_shows_family_hint_to_manager(client, world):
    client.force_login(world["manager"])
    other = world["make_group"](weekdays=TTS)
    pupil = world["student"]()
    world["enrol"](pupil)
    second = world["enrol"](pupil, group=other, start=D(2026, 9, 15))
    content = client.get(pupil.get_absolute_url()).content.decode()
    assert reverse("billing:enrollment_discount", args=[second.pk]) in content
    form = client.get(reverse("billing:enrollment_discount", args=[second.pk]))
    assert form.context["notice"] == "hint"


# --- review round 1 ---------------------------------------------------------------


def test_moved_lesson_gives_no_second_trial_S7_CA_02(world):
    """A September lesson moved to 01.10 stays billable in September (Q-05):
    a new student starting 01.10 has the trial there, not again in October."""
    manager, group = world["manager"], world["group"]
    first = Lesson.objects.get(group=group, date=SEPT_LESSONS[0])
    attendance.cancel_lesson(first, by=manager)
    last = Lesson.objects.get(group=group, date=SEPT_LESSONS[-1])
    attendance.reschedule_lesson(last, rescheduled_to_date=OCTOBER, by=manager)
    assert Lesson.objects.get(pk=last.pk).is_billable
    enrollment = world["enrol"](world["student"](studied_before=False), start=OCTOBER)
    attendance.open_month(group, year=2026, month=10, by=manager)
    september = services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=manager)
    october = services.charge_enrollment(enrollment, billing_month=OCTOBER, by=manager)
    assert (september.trial, september.lessons) == (True, 0)
    assert (october.trial, october.lessons, october.amount) == (False, 12, PRICE)


def test_start_after_the_months_last_lesson_has_the_trial_next_month_S7_CA_02(world):
    """September has exactly 12 lessons (the 13th cancelled); a new student
    starting 29.09 is not charged for September and has the trial in October."""
    manager, group = world["manager"], world["group"]
    extra = Lesson.objects.get(group=group, date=EXTRA_LESSON)
    attendance.cancel_lesson(extra, by=manager)
    enrollment = world["enrol"](world["student"](studied_before=False), start=D(2026, 9, 29))
    attendance.open_month(group, year=2026, month=10, by=manager)
    assert services.charge_month(group, billing_month=SEPTEMBER, by=manager).created == []
    october = services.charge_enrollment(enrollment, billing_month=OCTOBER, by=manager)
    assert (october.trial, october.lessons) == (True, 11)


def test_all_lessons_cancelled_has_its_own_message_S7_OOD_08(world):
    manager, group = world["manager"], world["group"]
    enrollment = world["enrol"](world["student"]())
    for lesson in Lesson.objects.filter(group=group, billing_month=SEPTEMBER):
        attendance.cancel_lesson(lesson, by=manager)
    with pytest.raises(ValidationError) as cancelled:
        services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=manager)
    with pytest.raises(ValidationError) as not_open:
        services.charge_enrollment(enrollment, billing_month=OCTOBER, by=manager)
    assert (
        cancelled.value.message_dict["billing_month"]
        != not_open.value.message_dict["billing_month"]
    )


# archiving and restoring (S7-API-01) -------------------------------------------


def test_cancelled_payment_leaves_the_balance_and_admin_restores_it(client, billed):
    manager, admin = billed["manager"], billed["admin"]
    payment, pupil = billed["payment"], billed["pupil"]
    with pytest.raises(ValidationError) as error:
        services.archive_payment(payment, reason=" ", by=manager)
    assert "archive_reason" in error.value.message_dict
    services.archive_payment(payment, reason="Ошибка суммы", by=manager)
    assert student_balance(pupil).paid == 0
    restore = reverse("billing:payment_restore", args=[payment.pk])
    client.force_login(manager)
    assert client.post(restore).status_code == 403
    client.force_login(admin)
    assert client.post(restore, {"next": pupil.get_absolute_url()}).status_code == 302
    assert student_balance(pupil).paid == 123_000


def test_cancelled_charge_leaves_the_balance_and_a_clashing_restore_is_refused(client, billed):
    manager, admin = billed["manager"], billed["admin"]
    charge, pupil, enrollment = billed["charge"], billed["pupil"], billed["enrollment"]
    services.archive_charge(charge, reason="Лишнее", by=manager)
    assert student_balance(pupil).charged == 0
    with pytest.raises(ValidationError):
        services.recalculate_charge(charge, amount=1, reason="x", by=manager)
    services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=manager)
    client.force_login(admin)
    response = client.post(reverse("billing:charge_restore", args=[charge.pk]), follow=True)
    assert Charge.all_objects.get(pk=charge.pk).is_archived
    assert any(m.level_tag == "error" for m in response.context["messages"])


def test_recalculating_a_cancelled_charge_is_a_refusal_without_a_field_S7_API_07(billed):
    services.archive_charge(billed["charge"], reason="Лишнее", by=billed["manager"])
    with pytest.raises(ValidationError) as error:
        services.recalculate_charge(billed["charge"], amount=1, reason="x", by=billed["manager"])
    assert not hasattr(error.value, "error_dict")


def test_student_card_shows_cancelled_rows_and_restore_only_to_admin(client, billed):
    services.archive_payment(billed["payment"], reason="Ошибка суммы", by=billed["manager"])
    restore = reverse("billing:payment_restore", args=[billed["payment"].pk])
    cancel = reverse("billing:charge_archive", args=[billed["charge"].pk])
    client.force_login(billed["manager"])
    content = client.get(billed["pupil"].get_absolute_url()).content.decode()
    assert "Ошибка суммы" in content and restore not in content and cancel in content
    client.force_login(billed["admin"])
    assert restore in client.get(billed["pupil"].get_absolute_url()).content.decode()


# archived groups and students (S7-API-02, Q-14) ----------------------------------


def test_archived_group_allows_a_sum_by_hand_but_not_by_rule(client, billed):
    manager, charge = billed["manager"], billed["charge"]
    billed["group"].archive(by=manager)
    with pytest.raises(ValidationError) as error:
        services.recalculate_charge(charge, amount=None, reason="x", by=manager)
    assert "group" in error.value.message_dict
    services.recalculate_charge(charge, amount=300_000, reason="Договорились", by=manager)
    assert charge_of(billed["enrollment"]).amount == 300_000
    client.force_login(manager)
    form = client.get(reverse("billing:charge_recalculate", args=[charge.pk])).context["form"]
    assert [value for value, _label in form.fields["mode"].choices] == ["manual"]
    page = client.get(
        reverse("billing:group_charges", args=[billed["group"].pk]) + "?month=2026-09"
    ).content.decode()
    assert reverse("billing:charge_recalculate", args=[charge.pk]) in page
    assert reverse("billing:enrollment_charge", args=[billed["fresh"].pk]) not in page


def test_archived_student_with_debt_is_listed_and_can_pay_Q_14(client, billed):
    manager, pupil = billed["manager"], billed["pupil"]
    pupil.archive(by=manager)
    client.force_login(manager)
    response = client.get(reverse("billing:debtor_list"))
    row = next(r for r in response.context["rows"] if r["object"].pk == pupil.pk)
    assert row["badge"] and row["muted"]
    response = client.post(
        reverse("billing:student_payment", args=[pupil.pk]),
        {"amount": "567 000", "paid_on": "2026-09-30", "method": "cash"},
    )
    assert response.status_code == 302
    assert student_balance(pupil).amount == 0


# one way to charge (S7-API-03) --------------------------------------------------


@pytest.mark.parametrize("action", ["charge_month", "charge_one"])
@pytest.mark.parametrize("month", ["zz", "0001-01", ""])
def test_both_charge_actions_answer_a_bad_month_alike_S7_API_03(client, billed, action, month):
    client.force_login(billed["manager"])
    _method, path, _data = _requests(billed)[action]
    response = client.post(path, {"billing_month": month}, HTTP_HX_REQUEST="true")
    assert response.status_code == 400
    assert response["HX-Reswap"] == "none"


@pytest.mark.parametrize("action", ["charge_month", "charge_one"])
def test_both_charge_actions_report_a_refusal_alike_S7_API_03(client, billed, action):
    client.force_login(billed["manager"])
    _method, path, _data = _requests(billed)[action]
    response = client.post(path, {"billing_month": "2026-10"}, follow=True)
    errors = [str(m) for m in response.context["messages"] if m.level_tag == "error"]
    assert len(errors) == 1 and "10.2026" in errors[0]


# smaller points ------------------------------------------------------------------


def test_student_card_query_count_does_not_grow_S7_OOD_04(client, world):
    """One course with a charge, discount and payment costs as many queries as three."""
    manager = world["manager"]
    client.force_login(manager)
    pupil = world["student"](studied_before=False)
    world["enrol"](pupil)

    def add_course(index, weekdays):
        other = world["make_group"](weekdays=weekdays, start_time=T(11 + 2 * index, 0))
        attendance.open_month(other, year=2026, month=9, by=manager)
        enrollment = world["enrol"](pupil, group=other, start=D(2026, 9, 15))
        services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=manager)
        services.set_discount(enrollment, kind=DiscountKind.FAMILY, by=manager)
        services.register_payment(
            pupil, amount=1_000, paid_on=D(2026, 9, 20), method=PaymentMethod.QR, by=manager
        )

    def count():
        with CaptureQueriesContext(connection) as queries:
            assert client.get(pupil.get_absolute_url()).status_code == 200
        return len(queries)

    add_course(0, TTS)
    few = count()
    add_course(1, MWF)
    add_course(2, TTS)
    assert count() == few


@pytest.mark.parametrize(
    ("kind", "extra", "field"),
    [
        (DiscountKind.FAMILY, {"percent": 30}, "percent"),
        (DiscountKind.FAMILY, {"fixed_price": 100_000}, "fixed_price"),
        (DiscountKind.PERCENT, {"percent": 10, "fixed_price": 1, "reason": "x"}, "fixed_price"),
        (DiscountKind.FIXED_PRICE, {"percent": 10, "fixed_price": 1, "reason": "x"}, "percent"),
    ],
)
def test_a_value_that_does_not_fit_the_kind_is_refused_S7_API_05(world, kind, extra, field):
    enrollment = world["enrol"](world["student"]())
    with pytest.raises(ValidationError) as error:
        services.set_discount(enrollment, kind=kind, by=world["manager"], **extra)
    assert field in error.value.message_dict


def test_discount_str_has_no_none_S7_OOD_06():
    assert "None" not in str(Discount(kind=DiscountKind.PERCENT))
    assert "None" not in str(Discount(kind=DiscountKind.FIXED_PRICE))


@pytest.mark.parametrize("role", list(Role))
def test_one_rule_for_money_and_prices_S7_OOD_05(make_user, role):
    from apps.billing.policy import can_see_money
    from apps.groups.policy import can_see_price

    user = make_user(f"u-{role}", role)
    assert can_see_money(user) == can_see_price(user) == (role in (Role.ADMIN, Role.MANAGER))


def test_withheld_fields_are_every_stored_field_S7_OOD_05(make_user):
    teacher = make_user("t", Role.TEACHER)
    withheld = history_withheld_fields(teacher)
    for model in (Charge, Discount, Payment):
        assert withheld[model] == {field.name for field in model._meta.concrete_fields}


# --- review round 2 ---------------------------------------------------------------


def _move_last_september_lesson_to(world, day):
    """Cancel 02.09 and move 28.09 to ``day`` in October: it stays billable in September."""
    manager, group = world["manager"], world["group"]
    attendance.cancel_lesson(Lesson.objects.get(group=group, date=SEPT_LESSONS[0]), by=manager)
    moved = Lesson.objects.get(group=group, date=SEPT_LESSONS[-1])
    attendance.reschedule_lesson(moved, rescheduled_to_date=day, by=manager)
    moved.refresh_from_db()
    assert moved.is_billable and moved.billing_month == SEPTEMBER
    return moved


def test_lessons_before_the_start_are_not_charged_in_a_later_month_S7_OOD_10(world):
    """September is the first month (its lesson moved to 06.10); October still
    has 02.10 before the start on 05.10: 11 lessons, no trial."""
    manager, group = world["manager"], world["group"]
    attendance.open_month(group, year=2026, month=10, by=manager)
    _move_last_september_lesson_to(world, D(2026, 10, 6))
    enrollment = world["enrol"](world["student"](), start=D(2026, 10, 5))
    september = services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=manager)
    october = services.charge_enrollment(enrollment, billing_month=OCTOBER, by=manager)
    assert (september.lessons, september.trial) == (1, False)
    assert (october.lessons, october.trial) == (11, False)


def test_transfer_with_lessons_before_its_start_is_left_for_the_manager_S7_OOD_10(world):
    manager, group = world["manager"], world["group"]
    other = world["make_group"](weekdays=TTS, start_time=T(14, 0))
    attendance.open_month(group, year=2026, month=10, by=manager)
    _move_last_september_lesson_to(world, D(2026, 10, 6))
    old = world["enrol"](world["student"](), group=other, start=D(2026, 9, 1))
    new = transfer(old, group, start_date=D(2026, 10, 5), by=manager)
    october = services.charge_month(group, billing_month=OCTOBER, by=manager)
    assert october.transfers == [new]
    table = group_charges_table(group, OCTOBER, can_change=True)
    row = next(r for r in table.rows if r["enrollment"].pk == new.pk)
    assert row["is_transfer"]


def test_trial_is_granted_once_whatever_the_order_S7_CA_09(world):
    """October is charged first with the trial; a later move makes September the
    first month too: September gets no second trial."""
    manager, group = world["manager"], world["group"]
    attendance.open_month(group, year=2026, month=10, by=manager)
    enrollment = world["enrol"](world["student"](studied_before=False), start=D(2026, 10, 2))
    october = services.charge_enrollment(enrollment, billing_month=OCTOBER, by=manager)
    assert (october.trial, october.lessons) == (True, 11)
    _move_last_september_lesson_to(world, D(2026, 10, 6))
    september = services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=manager)
    assert (september.trial, september.lessons) == (False, 1)
    assert Charge.objects.filter(enrollment=enrollment, trial=True).count() == 1


def test_a_cancelled_trial_charge_frees_the_trial(world):
    manager = world["manager"]
    enrollment = world["enrol"](world["student"](studied_before=False))
    charge = services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=manager)
    services.archive_charge(charge, reason="Ошибка", by=manager)
    again = services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=manager)
    assert again.trial is True


def test_start_billings_look_up_to_the_month_asked_S7_OOD_11(world):
    from apps.attendance.billing import start_billing_for

    group = world["group"]
    attendance.open_month(group, year=2026, month=10, by=world["manager"])
    upto_september = start_billing_for(group.pk, EXTRA_LESSON, up_to=SEPTEMBER)
    upto_october = start_billing_for(group.pk, EXTRA_LESSON, up_to=OCTOBER)
    assert upto_september.billing_month is None
    assert upto_october.billing_month == OCTOBER
    # ASSUMPTION(Q-15): the first lesson (30.09) is the unbilled «extra» one.
    assert upto_october.first_lesson_billable is False


def test_restore_goes_through_services_and_clears_the_reason_S7_OOD_12(client, billed):
    manager, admin = billed["manager"], billed["admin"]
    services.archive_charge(billed["charge"], reason="Лишнее", by=manager)
    services.archive_payment(billed["payment"], reason="Ошибка", by=manager)
    client.force_login(admin)
    for name, row in (("charge_restore", billed["charge"]), ("payment_restore", billed["payment"])):
        response = client.post(reverse(f"billing:{name}", args=[row.pk]), HTTP_HX_REQUEST="true")
        assert "HX-Redirect" in response
        row.refresh_from_db()
        assert not row.is_archived and row.archive_reason == ""
    assert services.restore_charge(billed["charge"], by=admin) is False


def test_remove_discount_refusal_is_a_message_not_a_500_S7_OOD_14(client, billed, monkeypatch):
    def refuse(*args, **kwargs):
        raise ValidationError({"enrollment": "Зачисление в архиве."})

    monkeypatch.setattr(services, "remove_discount", refuse)
    client.force_login(billed["manager"])
    path = reverse("billing:enrollment_discount_remove", args=[billed["enrollment"].pk])
    response = client.post(path, follow=True)
    assert response.status_code == 200
    assert [str(m) for m in response.context["messages"]] == ["Зачисление в архиве."]


def test_waiting_transfers_are_counted_apart_S7_API_12(client, world):
    manager, group = world["manager"], world["group"]
    other = world["make_group"](weekdays=TTS, start_time=T(14, 0))
    attendance.open_month(other, year=2026, month=9, by=manager)
    old = world["enrol"](world["student"]())
    transfer(old, other, start_date=D(2026, 9, 15), by=manager)
    table = group_charges_table(other, SEPTEMBER, can_change=True)
    assert (table.missing, table.transfers_missing) == (0, 1)
    client.force_login(manager)
    response = client.post(
        reverse("billing:group_charge_month", args=[other.pk]),
        {"billing_month": "2026-09"},
        follow=True,
    )
    texts = [str(m) for m in response.context["messages"]]
    assert len(texts) == 1 and "Иванов" in texts[0]
    page = client.get(links.group_charges_url(other.pk, SEPTEMBER)).content.decode()
    assert links.charge_month_url(other.pk) not in page
    assert group.pk != other.pk


def test_archived_group_has_no_charge_buttons_S7_API_14(client, billed):
    group = billed["group"]
    group.archive(by=billed["manager"])
    client.force_login(billed["manager"])
    page = client.get(links.group_charges_url(group.pk, SEPTEMBER)).content.decode()
    assert links.charge_month_url(group.pk) not in page
    assert links.charge_enrollment_url(billed["fresh"].pk) not in page
    assert links.archive_charge_url(billed["charge"].pk) in page


def test_group_table_offers_cancel_next_to_recalculate(client, billed):
    client.force_login(billed["manager"])
    page = client.get(links.group_charges_url(billed["group"].pk, SEPTEMBER)).content.decode()
    assert links.recalculate_url(billed["charge"].pk) in page
    assert links.archive_charge_url(billed["charge"].pk) in page


def test_debtors_query_count_with_an_archived_debtor(client, world):
    manager = world["manager"]
    client.force_login(manager)

    def count():
        with CaptureQueriesContext(connection) as queries:
            assert client.get(reverse("billing:debtor_list")).status_code == 200
        return len(queries)

    _with_contacts(_debtor(world, "Один"))
    _debtor(world, "Архивный").archive(by=manager)
    few = count()
    for index in range(4):
        _debtor(world, f"Ещё{index}").archive(by=manager)
    assert count() == few


# --- review round 3 ---------------------------------------------------------------


def _october_trial_then_september_first(world):
    """A new student from 02.10: October charged with the trial, then a move
    makes September the first month."""
    manager, group = world["manager"], world["group"]
    attendance.open_month(group, year=2026, month=10, by=manager)
    enrollment = world["enrol"](world["student"](studied_before=False), start=D(2026, 10, 2))
    october = services.charge_enrollment(enrollment, billing_month=OCTOBER, by=manager)
    assert october.trial
    _move_last_september_lesson_to(world, D(2026, 10, 6))
    return enrollment, october


def test_restoring_a_charge_cannot_bring_back_a_second_trial_S7_OOD_16(client, world):
    manager, admin = world["manager"], world["admin"]
    enrollment, october = _october_trial_then_september_first(world)
    services.archive_charge(october, reason="Ошибка", by=manager)
    september = services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=manager)
    assert september.trial
    with pytest.raises(ValidationError) as error:
        services.restore_charge(october, by=admin)
    assert "09.2026" in error.value.messages[0]
    client.force_login(admin)
    client.post(reverse("billing:charge_restore", args=[october.pk]))
    assert Charge.all_objects.get(pk=october.pk).is_archived
    assert Charge.objects.filter(enrollment=enrollment, trial=True).count() == 1


@pytest.mark.parametrize("manual_amount", [None, 420_000])
def test_restoring_charge_rechecks_trial_eligibility_S7_CA_21(client, world, manual_amount):
    manager, admin = world["manager"], world["admin"]
    pupil = world["student"](studied_before=False)
    enrollment = world["enrol"](pupil)
    charge = services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=manager)
    assert charge.trial and charge.lessons == 11
    if manual_amount is not None:
        charge = services.recalculate_charge(
            charge, amount=manual_amount, reason="Коррекция", by=manager
        )
    services.archive_charge(charge, reason="Ошибка", by=manager)
    pupil.studied_before = True
    pupil.save_as(manager)
    history_count = charge.history.count()

    client.force_login(admin)
    response = client.post(reverse("billing:charge_restore", args=[charge.pk]))
    assert response.status_code == 302
    charge.refresh_from_db()
    assert not charge.is_archived
    assert not charge.trial
    if manual_amount is None:
        assert (charge.amount, charge.calculated_amount, charge.lessons) == (690_000, 690_000, 12)
    else:
        assert charge.amount == manual_amount
        assert charge.reason == "Коррекция"
    assert charge.history.count() == history_count + 1
    change = charge.history.first()
    assert change.history_user == admin
    assert change.trial is False
    assert change.amount == charge.amount


def test_trial_on_an_archived_enrollment_does_not_count_S7_OOD_19(world):
    manager = world["manager"]
    pupil = world["student"](studied_before=False)
    wrong = world["enrol"](pupil)
    assert services.charge_enrollment(wrong, billing_month=SEPTEMBER, by=manager).trial
    wrong.archive(by=manager)
    other = world["make_group"](weekdays=TTS)
    attendance.open_month(other, year=2026, month=9, by=manager)
    right = world["enrol"](pupil, group=other, start=D(2026, 9, 1))
    assert services.charge_enrollment(right, billing_month=SEPTEMBER, by=manager).trial


def test_recalculation_by_rule_keeps_the_trial_S7_OOD_17(world):
    manager = world["manager"]
    _enrollment, october = _october_trial_then_september_first(world)
    recalculated = services.recalculate_charge(october, amount=None, reason="Цена", by=manager)
    assert (recalculated.trial, recalculated.lessons) == (True, 11)


def test_recalculation_drops_the_trial_with_a_message_when_the_student_has_none(client, world):
    manager = world["manager"]
    pupil = world["student"](studied_before=False)
    enrollment = world["enrol"](pupil)
    charge = services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=manager)
    pupil.studied_before = True
    pupil.save()
    client.force_login(manager)
    response = client.post(
        reverse("billing:charge_recalculate", args=[charge.pk]),
        {"mode": "rule", "reason": "Учился раньше", "record_version": record_version(charge)},
        follow=True,
    )
    assert charge_of(enrollment).trial is False
    assert len(list(response.context["messages"])) == 2


def test_cancelling_a_trial_charge_names_the_month_to_recalculate_S7_API_16(client, world):
    manager = world["manager"]
    enrollment, october = _october_trial_then_september_first(world)
    services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=manager)
    client.force_login(manager)
    response = client.post(
        reverse("billing:charge_archive", args=[october.pk]),
        {"archive_reason": "Ошибка", "record_version": record_version(october)},
        follow=True,
    )
    texts = [str(m) for m in response.context["messages"]]
    assert any("09.2026" in text for text in texts)
    from django.utils.translation import gettext

    card = client.get(enrollment.student.get_absolute_url()).content.decode()
    trial_badge = f'<span class="badge ml-1">{gettext("trial")}</span>'
    # September was charged while October held the trial; the cancelled October
    # row still shows it, so the manager sees which month to recalculate.
    assert card.count(trial_badge) == 1


def test_new_student_with_lessons_before_the_start_S7_OOD_18(world):
    manager, group = world["manager"], world["group"]
    attendance.open_month(group, year=2026, month=10, by=manager)
    _move_last_september_lesson_to(world, D(2026, 10, 6))
    enrollment = world["enrol"](world["student"](studied_before=False), start=D(2026, 10, 5))
    september = services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=manager)
    october = services.charge_enrollment(enrollment, billing_month=OCTOBER, by=manager)
    assert (september.lessons, september.trial) == (0, True)
    assert (october.lessons, october.trial) == (11, False)


def test_cancel_forms_explain_and_name_their_button(client, billed):
    client.force_login(billed["manager"])
    charge_form = client.get(reverse("billing:charge_archive", args=[billed["charge"].pk]))
    payment_form = client.get(reverse("billing:payment_archive", args=[billed["payment"].pk]))
    assert charge_form.context["submit_label"] != payment_form.context["submit_label"]
    assert str(charge_form.context["submit_label"]) in charge_form.content.decode()
    assert len(charge_form.context["intro"]) == 3  # student, month, what «Cancel» is for


def test_restoring_a_missing_charge_says_so_S7_OOD_20(world):
    with pytest.raises(ValidationError) as error:
        services.restore_charge(Charge(pk=999_999), by=world["admin"])
    missing = error.value.messages[0]
    with pytest.raises(ValidationError) as archived:
        services.archive_charge(Charge(pk=999_999), reason="x", by=world["admin"])
    assert missing != archived.value.messages[0]


def test_waiting_transfers_are_shown_next_to_the_button_S7_API_18(client, world):
    manager = world["manager"]
    other = world["make_group"](weekdays=TTS, start_time=T(14, 0))
    attendance.open_month(other, year=2026, month=9, by=manager)
    transfer(world["enrol"](world["student"]()), other, start_date=D(2026, 9, 15), by=manager)
    client.force_login(manager)
    response = client.get(links.group_charges_url(other.pk, SEPTEMBER))
    from django.utils.translation import ngettext

    assert response.context["table"].transfers_missing == 1
    note = ngettext(
        "%(count)s transfer waits: charge it in its row",
        "%(count)s transfers wait: charge them in their rows",
        1,
    ) % {"count": 1}
    assert note in response.content.decode()


def test_nobody_to_charge_is_not_everyone_charged_S7_API_20(client, world):
    client.force_login(world["manager"])
    response = client.post(
        reverse("billing:group_charge_month", args=[world["group"].pk]),
        {"billing_month": "2026-09"},
        follow=True,
    )
    texts = [str(m) for m in response.context["messages"]]
    assert len(texts) == 1
    everyone = "Everyone is already charged for %(month)s."
    from django.utils.translation import gettext

    assert texts[0] != gettext(everyone) % {"month": "09.2026"}


# --- review round 4 ---------------------------------------------------------------


def test_restore_refusal_points_to_a_way_that_works_S7_OOD_21(client, world):
    """The refusal says «charge the month again»; doing so gives October
    without the trial, and the student keeps one live trial."""
    from django.utils.translation import gettext

    manager, admin = world["manager"], world["admin"]
    enrollment, october = _october_trial_then_september_first(world)
    services.archive_charge(october, reason="Ошибка", by=manager)
    services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=manager)
    client.force_login(admin)
    response = client.post(reverse("billing:charge_restore", args=[october.pk]), follow=True)
    advice = gettext(
        "The trial lesson is already in the charge for %(month)s. "
        "Charge %(this)s again instead of restoring."
    ) % {"month": "09.2026", "this": "10.2026"}
    assert any(advice in str(m) for m in response.context["messages"])
    again = services.charge_enrollment(enrollment, billing_month=OCTOBER, by=manager)
    # All October lessons are on or after the start (02.10): 12, without the trial.
    assert (again.trial, again.lessons) == (False, 12)
    assert Charge.objects.filter(enrollment__student=enrollment.student, trial=True).count() == 1


def _cancel_message(client, charge):
    response = client.post(
        reverse("billing:charge_archive", args=[charge.pk]),
        {"archive_reason": "Ошибка", "record_version": record_version(charge)},
        follow=True,
    )
    return [str(m) for m in response.context["messages"]]


def test_freed_trial_names_the_first_billing_month_S7_OOD_22(client, world):
    """Only later months are charged: the hint names September, the first
    billing month, and says to charge it — not the earliest charge left."""
    from django.utils.translation import gettext

    manager, group = world["manager"], world["group"]
    attendance.open_month(group, year=2026, month=11, by=manager)
    enrollment, october = _october_trial_then_september_first(world)
    november = D(2026, 11, 1)
    services.charge_enrollment(enrollment, billing_month=november, by=manager)
    client.force_login(manager)
    texts = _cancel_message(client, october)
    assert gettext("The trial lesson is freed: charge %(month)s.") % {"month": "09.2026"} in texts


def test_freed_trial_says_recalculate_when_the_month_is_charged_S7_OOD_22(client, world):
    from django.utils.translation import gettext

    manager = world["manager"]
    enrollment, october = _october_trial_then_september_first(world)
    services.charge_enrollment(enrollment, billing_month=SEPTEMBER, by=manager)
    client.force_login(manager)
    texts = _cancel_message(client, october)
    expected = gettext("The trial lesson is freed: recalculate %(month)s.") % {"month": "09.2026"}
    assert expected in texts


def test_restore_is_refused_on_an_archived_enrollment_S7_OOD_23(world):
    """The trial moved to the student's other enrollment once the first one
    was archived; its old charge cannot come back."""
    manager, admin = world["manager"], world["admin"]
    pupil = world["student"](studied_before=False)
    first = world["enrol"](pupil)
    old = services.charge_enrollment(first, billing_month=SEPTEMBER, by=manager)
    services.archive_charge(old, reason="Не тот ученик", by=manager)
    first.archive(by=manager)
    other = world["make_group"](weekdays=TTS)
    attendance.open_month(other, year=2026, month=9, by=manager)
    second = world["enrol"](pupil, group=other, start=D(2026, 9, 1))
    assert services.charge_enrollment(second, billing_month=SEPTEMBER, by=manager).trial
    with pytest.raises(ValidationError):
        services.restore_charge(old, by=admin)
    assert Charge.all_objects.get(pk=old.pk).is_archived


def test_cancel_forms_go_back_with_back_not_cancel_S7_OOD_24(client, billed):
    from django.utils.translation import gettext

    client.force_login(billed["manager"])
    page = client.get(reverse("billing:charge_archive", args=[billed["charge"].pk]))
    content = page.content.decode()
    assert f'class="btn">{gettext("Back")}</a>' in content
    assert f'class="btn">{gettext("Cancel")}</a>' not in content
    other_form = client.get(reverse("billing:student_payment", args=[billed["pupil"].pk]))
    assert f'class="btn">{gettext("Cancel")}</a>' in other_form.content.decode()


# --- UI polish after the interface check ------------------------------------------


def test_cancel_forms_submit_in_red(client, billed):
    client.force_login(billed["manager"])
    for path in (
        reverse("billing:charge_archive", args=[billed["charge"].pk]),
        reverse("billing:payment_archive", args=[billed["payment"].pk]),
    ):
        content = client.get(path).content.decode()
        assert '<button type="submit" class="btn btn-danger">' in content
    form = client.get(reverse("billing:student_payment", args=[billed["pupil"].pk]))
    assert '<button type="submit" class="btn btn-primary">' in form.content.decode()


def test_back_label_only_where_a_form_asks_for_it():
    """``submit_label`` alone keeps «Cancel»; only ``cancel_label`` changes it."""
    from django.contrib.auth.models import AnonymousUser
    from django.template.loader import render_to_string
    from django.test import RequestFactory
    from django.utils.translation import gettext

    request = RequestFactory().get("/")
    request.user = AnonymousUser()
    html = render_to_string(
        "ui/form.html",
        {"submit_label": "Сделать", "cancel_url": "/back/", "page_title": "x", "list_url": "/"},
        request=request,
    )
    assert f'class="btn">{gettext("Cancel")}</a>' in html
    html = render_to_string(
        "ui/form.html",
        {
            "submit_label": "Сделать",
            "cancel_label": "Назад!",
            "cancel_url": "/",
            "page_title": "x",
            "list_url": "/",
        },
        request=request,
    )
    assert 'class="btn">Назад!</a>' in html


@pytest.mark.parametrize(
    ("level", "css"),
    [
        ("error", "bg-danger-soft text-danger"),
        ("warning", "bg-warning-soft text-warning"),
        ("info", "bg-accent-soft text-accent"),
        ("success", "bg-success-soft text-success"),
    ],
)
def test_messages_have_a_style_per_level(level, css):
    from django.contrib.messages import constants
    from django.contrib.messages.storage.base import Message
    from django.template.loader import render_to_string

    message = Message(getattr(constants, level.upper()), "Текст")
    html = render_to_string("components/messages.html", {"messages": [message]})
    assert css in html


def test_messages_asking_for_action_are_warnings(client, world):
    manager = world["manager"]
    enrollment, october = _october_trial_then_september_first(world)
    client.force_login(manager)
    response = client.post(
        reverse("billing:charge_archive", args=[october.pk]),
        {"archive_reason": "Ошибка", "record_version": record_version(october)},
        follow=True,
    )
    levels = [m.level_tag for m in response.context["messages"]]
    assert levels == ["success", "warning"]
    other = world["make_group"](weekdays=TTS, start_time=T(16, 0))
    attendance.open_month(other, year=2026, month=9, by=manager)
    transfer(
        world["enrol"](world["student"]("Перевод")), other, start_date=D(2026, 9, 15), by=manager
    )
    response = client.post(
        reverse("billing:group_charge_month", args=[other.pk]),
        {"billing_month": "2026-09"},
        follow=True,
    )
    assert [m.level_tag for m in response.context["messages"]] == ["warning"]


def test_discount_actions_go_through_row_actions_with_one_next(client, billed):
    client.force_login(billed["manager"])
    card_url = billed["pupil"].get_absolute_url()
    content = client.get(card_url).content.decode()
    discount = reverse("billing:enrollment_discount", args=[billed["enrollment"].pk])
    assert f'href="{discount}?next=' in content
    assert f"{discount}?next={card_url}?next" not in content
    remove = reverse("billing:enrollment_discount_remove", args=[billed["enrollment"].pk])
    assert f'hx-post="{remove}"' in content


def test_student_without_enrollments_sees_an_empty_discounts_line(client, world):
    from django.utils.translation import gettext

    client.force_login(world["manager"])
    pupil = world["student"]("Без групп")
    content = client.get(pupil.get_absolute_url()).content.decode()
    assert gettext("No active enrollments: no discounts.") in content


def test_group_charges_page_uses_the_sheet_frame(client, billed):
    client.force_login(billed["manager"])
    content = client.get(links.group_charges_url(billed["group"].pk, SEPTEMBER)).content.decode()
    assert '<div class="card sheet-frame">' in content
    assert "sheet-boxed" not in content


def test_payment_form_offers_the_debt_and_debtors_list_receives_it(client, billed):
    manager, pupil = billed["manager"], billed["pupil"]
    debt = -student_balance(pupil).amount
    assert debt > 0
    client.force_login(manager)
    url = reverse("billing:student_payment", args=[pupil.pk])
    page = client.get(url)
    assert page.context["form"].initial["amount"] == debt
    assert page.context["form"]["method"].value() == PaymentMethod.CASH
    assert 'type="radio"' in page.content.decode()
    debtors = client.get(reverse("billing:debtor_list")).content.decode()
    assert f"{url}?next=%2Fdebtors%2F" in debtors
    assert "data-modal" in debtors


def test_a_lone_row_link_is_a_button_not_a_menu(client, billed):
    client.force_login(billed["manager"])
    debtors = client.get(reverse("billing:debtor_list")).content.decode()
    url = reverse("billing:student_payment", args=[billed["pupil"].pk])
    assert f'href="{url}?next=%2Fdebtors%2F" class="btn btn-sm" data-modal' in debtors
    assert 'role="menuitem"' not in debtors


def test_debtors_list_totals_everyone_the_filters_chose(client, billed):
    client.force_login(billed["manager"])
    debt = -student_balance(billed["pupil"]).amount
    response = client.get(reverse("billing:debtor_list"))
    page = response.content.decode()
    # The label spans Student and Groups; the contact column after Debt stays empty.
    assert 'colspan="2">Итого: 1 должник</th>' in page
    assert response.context["list_total"]["after"] == 1
    assert format_sum(debt) in page.split("<tfoot>")[1]


def test_payments_list_totals_what_the_filters_chose(client, billed):
    client.force_login(billed["manager"])
    response = client.get(reverse("billing:payment_list"))
    total = response.context["list_total"]
    assert total["value"] == format_sum(123_000)
    assert total["before"] + 1 + total["after"] == len(response.context["headers"])
    assert "Итого по выбранным фильтрам" in response.content.decode().split("<tfoot>")[1]


def test_payments_list_filters_by_month_and_totals_it(client, billed):
    client.force_login(billed["manager"])
    url = reverse("billing:payment_list")
    paid = Payment.objects.get(student=billed["pupil"])
    month = f"{paid.paid_on:%Y-%m}"
    response = client.get(url, {"month": month})
    assert month in [value for value, _ in response.context["filters"][0][1]]
    assert response.context["list_total"]["value"] == format_sum(123_000)
    Payment.objects.filter(pk=paid.pk).update(
        paid_on=paid.paid_on.replace(day=1) - datetime.timedelta(days=1)
    )
    response = client.get(url, {"month": month})
    assert response.context["list_total"]["value"] == format_sum(0)


def test_home_shows_what_came_in_this_month(client, billed):
    from apps.billing.home import received_stat

    paid = Payment.objects.get(student=billed["pupil"])
    stat = received_stat(billed["manager"], paid.paid_on)
    assert stat.value == format_sum(123_000)
    assert stat.url == f"{reverse('billing:payment_list')}?month={paid.paid_on:%Y-%m}"
    assert stat.note == "1 оплата"
    client.force_login(billed["manager"])
    assert "Принято за месяц" in client.get("/").content.decode()
