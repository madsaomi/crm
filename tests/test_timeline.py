"""Student card timeline (apps.students.timeline and app sources)."""

import datetime

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.accounts.roles import Role
from apps.attendance.models import Attendance, AttendanceStatus, Lesson
from apps.billing.models import Charge, Discount, DiscountKind, Payment, PaymentMethod
from apps.billing.timeline import charge_events, discount_events, payment_events
from apps.catchups.models import CatchUp
from apps.comments.models import Comment
from apps.contracts.models import Contract
from apps.groups.models import Enrollment, EnrollmentStatus
from apps.students.models import Contact, ContactKind, Student
from apps.students.timeline import (
    KIND_ATTENDANCE,
    KIND_BILLING,
    KIND_CATCHUPS,
    KIND_CHANGES,
    KIND_COMMUNICATION,
    TimelineEvent,
    TimelineSource,
    register_timeline_source,
    timeline_for,
    timeline_page,
    unregister_timeline_source,
)
from apps.tasks.models import Interaction, InteractionDirection, InteractionKind, Task, TaskStatus
from apps.tasks.timeline import interaction_events, task_events
from apps.waitlist.models import Application
from apps.waitlist.timeline import application_events
from tests import test_groups

pytestmark = pytest.mark.django_db

world = test_groups.world
make_group = test_groups.make_group


def _make_student(last_name="Иванов", first_name="Иван", **extra) -> Student:
    return Student.objects.create(last_name=last_name, first_name=first_name, **extra)


def test_timeline_merges_and_orders_descending(make_user):
    admin = make_user("tl_admin", Role.ADMIN)
    student = _make_student()
    now = timezone.now()

    def src_a(s, u, before, limit):
        return [
            TimelineEvent(
                at=now - datetime.timedelta(hours=3),
                kind=KIND_CHANGES,
                icon="history",
                title="Old A",
            ),
            TimelineEvent(
                at=now - datetime.timedelta(hours=1),
                kind=KIND_CHANGES,
                icon="history",
                title="New A",
            ),
        ]

    def src_b(s, u, before, limit):
        return [
            TimelineEvent(
                at=now - datetime.timedelta(hours=2),
                kind=KIND_BILLING,
                icon="cash",
                title="Mid B",
            ),
        ]

    register_timeline_source(
        TimelineSource(
            key="_test_a", label="A", roles=(Role.ADMIN,), events=src_a, kind=KIND_CHANGES
        )
    )
    register_timeline_source(
        TimelineSource(
            key="_test_b", label="B", roles=(Role.ADMIN,), events=src_b, kind=KIND_BILLING
        )
    )
    try:
        events = timeline_for(student, admin, limit=10)
        titles = [e.title for e in events]
        assert titles.index("New A") < titles.index("Mid B") < titles.index("Old A")
    finally:
        unregister_timeline_source("_test_a")
        unregister_timeline_source("_test_b")


def test_timeline_limit_and_load_more_pagination(client, make_user):
    admin = make_user("tl_pag_admin", Role.ADMIN)
    student = _make_student()
    base = timezone.now()

    for i in range(5):
        comment = Comment.objects.create(
            target=student,
            author=admin,
            text=f"Comment {i}",
        )
        Comment.all_objects.filter(pk=comment.pk).update(
            created_at=base - datetime.timedelta(minutes=5 - i)
        )

    page1 = timeline_page(student, admin, limit=2, kind=KIND_COMMUNICATION)
    assert len(page1.events) == 2
    assert page1.has_more is True
    assert page1.events[0].details == "Comment 4"
    assert page1.events[1].details == "Comment 3"

    before_dt = datetime.datetime.fromisoformat(page1.next_before)
    page2 = timeline_page(student, admin, before=before_dt, limit=2, kind=KIND_COMMUNICATION)
    assert len(page2.events) == 2
    assert page2.has_more is True
    assert page2.events[0].details == "Comment 2"
    assert page2.events[1].details == "Comment 1"

    client.force_login(admin)
    url = reverse("students:student_timeline", args=[student.pk])
    resp = client.get(url, {"kind": KIND_COMMUNICATION, "before": page1.next_before})
    assert resp.status_code == 200
    assert b"Comment 2" in resp.content
    assert b"Comment 4" not in resp.content


def test_timeline_invalid_before_returns_400(client, make_user):
    admin = make_user("tl_bad_admin", Role.ADMIN)
    student = _make_student()
    client.force_login(admin)
    url = reverse("students:student_timeline", args=[student.pk])
    resp = client.get(url, {"before": "not-a-date"})
    assert resp.status_code == 400
    assert resp.headers.get("HX-Reswap") == "none"


def test_timeline_filter_by_kind_and_attendance_only_absences(client, world, make_user):
    manager = world["manager"]
    group = make_group(world)
    student = _make_student()
    enrollment = Enrollment.objects.create(
        student=student, group=group, contract_number="LS-101", start_date=group.start_date
    )
    lesson1 = Lesson.objects.create(
        group=group,
        date=datetime.date(2026, 9, 2),
        start_time=datetime.time(9, 0),
        duration_minutes=90,
        billing_month=datetime.date(2026, 9, 1),
    )
    lesson2 = Lesson.objects.create(
        group=group,
        date=datetime.date(2026, 9, 4),
        start_time=datetime.time(9, 0),
        duration_minutes=90,
        billing_month=datetime.date(2026, 9, 1),
    )
    Attendance.objects.create(
        lesson=lesson1, enrollment=enrollment, status=AttendanceStatus.PRESENT
    )
    Attendance.objects.create(lesson=lesson2, enrollment=enrollment, status=AttendanceStatus.ABSENT)
    Payment.objects.create(
        student=student,
        amount=300_000,
        paid_on=datetime.date(2026, 9, 5),
        method=PaymentMethod.CASH,
        received_by=manager,
    )
    CatchUp.objects.create(
        student=student,
        enrollment=enrollment,
        supporter=make_user("sup1", Role.SUPPORTER),
        room=world["room"],
        date=datetime.date(2026, 9, 6),
        start_time=datetime.time(15, 0),
    )
    Interaction.objects.create(
        student=student,
        kind=InteractionKind.CALL,
        direction=InteractionDirection.OUT,
        summary="Called parent",
        author=manager,
    )

    att_events = timeline_for(student, manager, kind=KIND_ATTENDANCE)
    assert len(att_events) == 1
    assert att_events[0].kind == KIND_ATTENDANCE

    bill_events = timeline_for(student, manager, kind=KIND_BILLING)
    assert len(bill_events) == 1
    assert "300 000" in bill_events[0].title

    catchup_events = timeline_for(student, manager, kind=KIND_CATCHUPS)
    assert len(catchup_events) == 1

    comm_events = timeline_for(student, manager, kind=KIND_COMMUNICATION)
    assert any("Called parent" in e.details for e in comm_events)

    client.force_login(manager)
    url = reverse("students:student_timeline", args=[student.pk])
    resp = client.get(url, {"kind": KIND_BILLING})
    assert resp.status_code == 200
    assert "300 000" in resp.content.decode("utf-8")
    assert "Called parent" not in resp.content.decode("utf-8")


def test_timeline_permissions_teacher_and_foreign_student(client, world):
    manager = world["manager"]
    teacher_own = world["aysulu"]
    teacher_other = world["bekzod"]
    group = make_group(world, teacher=teacher_own)
    student = _make_student()
    Contact.objects.create(student=student, phone="998901234567", kind=ContactKind.MOTHER)
    Enrollment.objects.create(
        student=student, group=group, contract_number="LS-999", start_date=group.start_date
    )
    Contract.objects.create(student=student, number="LS-999")
    Payment.objects.create(
        student=student,
        amount=500_000,
        paid_on=datetime.date(2026, 9, 5),
        method=PaymentMethod.CARD,
        received_by=manager,
    )

    # Own teacher sees student timeline, but NO payments, contracts, contract numbers or phones.
    teacher_events = timeline_for(student, teacher_own)
    assert teacher_events
    joined = "\n".join(f"{e.title} {e.details}" for e in teacher_events)
    assert "500 000" not in joined
    assert "LS-999" not in joined
    assert "90 123" not in joined
    assert "998901234567" not in joined
    assert all(e.kind != KIND_BILLING for e in teacher_events)

    # Foreign teacher sees nothing and gets 404 on endpoint.
    assert timeline_for(student, teacher_other) == []
    client.force_login(teacher_other)
    url = reverse("students:student_timeline", args=[student.pk])
    assert client.get(url).status_code == 404


def test_timeline_requires_sign_in(client):
    student = _make_student()
    url = reverse("students:student_timeline", args=[student.pk])

    response = client.get(url)

    assert response.status_code == 302
    assert response.url.startswith(reverse("login"))


def test_timeline_query_count_does_not_grow_with_events(client, world):
    """One page costs the same number of queries for 2 or 12 events of each kind (no N+1)."""
    manager = world["manager"]
    group = make_group(world)
    student = _make_student()
    enrollment = Enrollment.objects.create(
        student=student, group=group, contract_number="LS-200", start_date=group.start_date
    )

    def add_events(days):
        for day in days:
            Payment.objects.create(
                student=student,
                amount=100_000 * day,
                paid_on=datetime.date(2026, 9, day),
                method=PaymentMethod.CASH,
                received_by=manager,
            )
            Comment.objects.create(target=student, author=manager, text=f"Note {day}")
            lesson = Lesson.objects.create(
                group=group,
                date=datetime.date(2026, 9, day),
                start_time=datetime.time(9, 0),
                duration_minutes=90,
                billing_month=datetime.date(2026, 9, 1),
            )
            Attendance.objects.create(
                lesson=lesson, enrollment=enrollment, status=AttendanceStatus.ABSENT
            )

    client.force_login(manager)
    url = reverse("students:student_timeline", args=[student.pk])

    def count_queries():
        with CaptureQueriesContext(connection) as queries:
            response = client.get(url)
        assert response.status_code == 200
        return len(queries)

    add_events(range(1, 3))
    few = count_queries()
    add_events(range(3, 13))
    assert count_queries() == few
    assert few <= 32  # about ten sources, one or two queries each


@pytest.mark.parametrize("role", [Role.ADMIN, Role.MANAGER, Role.SUPPORTER, Role.TEACHER])
def test_student_card_opens_with_timeline_for_all_roles(client, world, make_user, role):
    user = world["aysulu"] if role == Role.TEACHER else make_user(f"u_{role}", role)
    group = make_group(world)
    student = _make_student()
    Enrollment.objects.create(
        student=student, group=group, contract_number="LS-300", start_date=group.start_date
    )
    client.force_login(user)
    resp = client.get(student.get_absolute_url())
    assert resp.status_code == 200
    assert b'id="student-timeline"' in resp.content
    assert b'hx-trigger="load"' in resp.content


def test_student_card_facts_and_money_columns_follow_role_policies(client, world):
    group = make_group(world)
    student = _make_student(birth_date=datetime.date(2014, 1, 23))
    contact = Contact.objects.create(student=student, phone="998901234567", kind=ContactKind.MOTHER)
    enrollment = Enrollment.objects.create(
        student=student, group=group, contract_number="LS-301", start_date=group.start_date
    )
    Charge.objects.create(
        enrollment=enrollment,
        billing_month=timezone.localdate().replace(day=1),
        base_price=690_000,
        lessons=12,
        calculated_amount=690_000,
        amount=690_000,
    )

    client.force_login(world["manager"])
    html = client.get(student.get_absolute_url()).content.decode()
    assert "23.01.2014" in html
    assert f'href="{contact.phone_uri}"' in html.partition('id="student-groups"')[0]
    groups = html.partition('id="student-groups"')[2].partition("</section>")[0]
    assert "За месяц" in groups and "Баланс" in groups and "690 000" in groups
    assert enrollment.contract_number in groups

    client.force_login(world["aysulu"])
    reply = client.get(student.get_absolute_url())
    assert reply.status_code == 200
    html = reply.content.decode()
    assert "23.01.2014" in html and 'class="facts"' in html
    groups = html.partition('id="student-groups"')[2].partition("</section>")[0]
    assert group.get_absolute_url() in groups
    for hidden in (contact.phone_uri, contact.phone_display, enrollment.contract_number, "690 000"):
        assert hidden not in html
    for hidden in ("За месяц", "Баланс", "Договор"):
        assert hidden not in groups
    assert 'id="student-billing"' not in html


def test_student_card_orders_groups_and_uses_one_activity_feed(client, world):
    group = make_group(world)
    student = _make_student()
    current = Enrollment.objects.create(
        student=student, group=group, contract_number="LS-302", start_date=group.start_date
    )
    former_start = group.start_date + datetime.timedelta(days=7)
    former = Enrollment.objects.create(
        student=student,
        group=group,
        contract_number="LS-303",
        start_date=former_start,
        end_date=former_start,
        status=EnrollmentStatus.LEFT,
        left_reason="Moved to another city",
    )
    manager = world["manager"]
    Comment.objects.create(target=student, author=manager, text="Followed up with the family")
    client.force_login(manager)

    html = client.get(student.get_absolute_url()).content.decode()
    assert html.index(current.contract_number) < html.index("Прежние группы")
    assert html.index("Прежние группы") < html.index(former.contract_number)
    assert "Moved to another city" in html
    assert 'id="student-activity"' in html and 'id="history-title"' not in html
    assert html.index('id="comments"') < html.index('id="record-tasks"')
    assert html.index('id="record-tasks"') < html.index('id="student-timeline"')
    assert "Followed up with the family" not in html
    timeline = client.get(reverse("students:student_timeline", args=[student.pk]))
    assert timeline.content.count(b"Followed up with the family") == 1


def test_timeline_tabs_keep_an_id_and_say_which_is_pressed(client, make_user):
    # A stable id lets htmx put the focus back on the tab after the swap.
    admin = make_user("tl_tabs_admin", Role.ADMIN)
    student = _make_student()
    client.force_login(admin)
    url = reverse("students:student_timeline", args=[student.pk])

    content = client.get(url, {"kind": KIND_COMMUNICATION}).content.decode()
    assert f'id="timeline-kind-{KIND_COMMUNICATION}" aria-pressed="true"' in content
    assert 'id="timeline-kind-all" aria-pressed="false"' in content

    content = client.get(url).content.decode()
    assert 'id="timeline-kind-all" aria-pressed="true"' in content
    assert f'id="timeline-kind-{KIND_COMMUNICATION}" aria-pressed="false"' in content


def test_load_more_sends_focus_to_the_first_loaded_day(client, make_user):
    admin = make_user("tl_more_admin", Role.ADMIN)
    student = _make_student()
    Comment(target=student, author=admin, text="Позвонить маме").save()
    client.force_login(admin)
    url = reverse("students:student_timeline", args=[student.pk])
    before = (timezone.now() + datetime.timedelta(hours=1)).isoformat()

    appended = client.get(url, {"before": before}).content.decode()
    assert "Позвонить маме" in appended
    assert 'class="activity-day mt-4 first:mt-0" tabindex="-1" autofocus>' in appended
    assert appended.count("autofocus") == 1

    # The first page (a filter tab) must not move the focus to a heading.
    first_page = client.get(url).content.decode()
    assert "Позвонить маме" in first_page
    assert "autofocus" not in first_page


# --- billing sources: details, paging and the limit ---------------------------------


def test_billing_payment_details_paging_and_limit(world):
    student = _make_student()
    manager = world["manager"]
    day = datetime.date(2026, 9, 1)
    first = Payment.objects.create(
        student=student,
        amount=100_000,
        paid_on=day,
        method=PaymentMethod.CASH,
        received_by=manager,
    )
    second = Payment.objects.create(
        student=student,
        amount=200_000,
        paid_on=day + datetime.timedelta(days=1),
        method=PaymentMethod.CARD,
        comment="За сентябрь",
        received_by=manager,
    )
    third = Payment.objects.create(
        student=student,
        amount=300_000,
        paid_on=day + datetime.timedelta(days=1),
        method=PaymentMethod.CASH,
        received_by=manager,
    )
    # Same day: the time of creation decides the order (the clock may be coarse).
    for payment, hour in ((first, 9), (second, 10), (third, 11)):
        Payment.objects.filter(pk=payment.pk).update(
            created_at=datetime.datetime(2026, 9, payment.paid_on.day, hour, tzinfo=datetime.UTC)
        )

    events = payment_events(student, manager, None, limit=10)

    assert "300 000" in events[0].title
    assert "200 000" in events[1].title
    assert "100 000" in events[2].title
    assert "За сентябрь" in events[1].details
    assert "За сентябрь" not in events[0].details
    # Paging stops before the boundary: the payment at ``before`` is not repeated.
    paged = payment_events(student, manager, events[1].at, limit=10)
    assert [event.title for event in paged] == [events[2].title]
    # The limit stops the loop as soon as it is reached.
    assert len(payment_events(student, manager, None, limit=1)) == 1


def test_interaction_timeline_names_the_next_step(world):
    student = _make_student()
    manager = world["manager"]
    Interaction.objects.create(
        student=student,
        kind=InteractionKind.CALL,
        direction=InteractionDirection.OUT,
        summary="Позвонили родителям",
        next_step="Передать преподавателю",
        author=manager,
    )

    [event] = interaction_events(student, manager, None, limit=10)

    assert event.details == "Позвонили родителям · Передать преподавателю"
    assert event.archive_url  # a manager may archive it


def test_task_timeline_shows_the_result_or_the_due_date(world):
    student = _make_student()
    manager = world["manager"]
    open_task = Task.objects.create(
        title="Позвонить",
        assignee=manager,
        created_by=manager,
        due_date=datetime.date(2026, 9, 10),
        student=student,
    )
    done = Task.objects.create(
        title="Проверить",
        assignee=manager,
        created_by=manager,
        due_date=datetime.date(2026, 9, 11),
        status=TaskStatus.DONE,
        result="Всё сделано",
        done_by=manager,
        student=student,
    )
    Task.objects.filter(pk=done.pk).update(
        done_at=datetime.datetime(2026, 9, 11, 10, tzinfo=datetime.UTC)
    )
    Task.objects.filter(pk=open_task.pk).update(
        created_at=datetime.datetime(2026, 9, 1, 9, tzinfo=datetime.UTC)
    )

    events = task_events(student, manager, None, limit=10)

    details = {event.details for event in events}
    assert details == {"Всё сделано", "10.09.2026"}
    assert all(event.url for event in events)


def test_application_timeline_lists_level_branch_and_reason(world):
    student = _make_student()
    application = Application.objects.create(
        student=student,
        direction=world["kids"],
        level=world["kids56"],
        branch=world["saraev"],
        status_reason="Не пришёл",
    )
    other = Application.objects.create(
        student=student,
        direction=world["ielts"],
        constraints="Только вечером",
    )

    events = application_events(student, world["manager"], None, limit=10)

    by_url = {event.url: event for event in events}
    first = by_url[application.get_absolute_url()]
    assert str(world["kids56"]) in first.details
    assert str(world["saraev"]) in first.details
    assert "Не пришёл" in first.details
    # Without a status reason the constraints take its place.
    assert "Только вечером" in by_url[other.get_absolute_url()].details


def test_billing_charge_and_discount_details(world):
    student = _make_student()
    group = make_group(world)
    enrollment = Enrollment.objects.create(
        student=student, group=group, contract_number="LS-77", start_date=group.start_date
    )
    Charge.objects.create(
        enrollment=enrollment,
        billing_month=datetime.date(2026, 9, 1),
        base_price=690_000,
        lessons=12,
        discount_kind=DiscountKind.PERCENT,
        discount_percent=10,
        calculated_amount=621_000,
        amount=600_000,
        reason="Скидка родственнику",
    )

    [charge] = charge_events(student, world["manager"], None, limit=10)

    assert str(group) in charge.details
    assert "10%" in charge.details
    assert "Скидка родственнику" in charge.details

    Discount.objects.create(
        enrollment=enrollment, kind=DiscountKind.PERCENT, percent=10, reason="Семейная скидка"
    )

    [discount] = discount_events(student, world["manager"], None, limit=10)

    assert str(group) in discount.details
    assert "Семейная скидка" in discount.details
