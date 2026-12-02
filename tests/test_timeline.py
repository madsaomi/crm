"""Student card timeline (apps.students.timeline and app sources)."""

import datetime

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.accounts.roles import Role
from apps.attendance.models import Attendance, AttendanceStatus, Lesson
from apps.billing.models import Payment, PaymentMethod
from apps.catchups.models import CatchUp
from apps.comments.models import Comment
from apps.contracts.models import Contract
from apps.groups.models import Enrollment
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
from apps.tasks.models import Interaction, InteractionDirection, InteractionKind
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
