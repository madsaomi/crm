"""Restoring from the trash never ends in a server error: a record that would
clash with what was entered since is refused with a message and stays in the
trash."""

import pytest
from django.urls import reverse

from apps.attendance.models import Attendance, AttendanceStatus
from apps.attendance.services import open_month
from apps.groups.models import Enrollment
from apps.students.models import Student
from tests.test_groups import make_group, world  # noqa: F401


def new_student(name):
    return Student.objects.create(last_name=name, first_name="Тест")


@pytest.fixture
def admin_client(client, world):  # noqa: F811
    client.force_login(world["admin"])
    return client


def test_old_mark_is_not_restored_over_a_newer_one(admin_client, world):  # noqa: F811
    admin = world["admin"]
    group = make_group(world)
    lesson = open_month(group, year=2026, month=9, by=admin)[0]
    enrollment = Enrollment.objects.create(
        group=group, student=new_student("Старый"), start_date=lesson.date, contract_number="T-1"
    )
    old = Attendance.objects.create(
        lesson=lesson, enrollment=enrollment, status=AttendanceStatus.ABSENT
    )
    old.archive(by=admin)
    Attendance.objects.create(lesson=lesson, enrollment=enrollment, status=AttendanceStatus.PRESENT)
    url = reverse("audit:restore", args=["attendance.attendance", old.pk])
    response = admin_client.post(url, follow=True, HTTP_ACCEPT_LANGUAGE="en")
    assert response.status_code == 200
    assert b"cannot be restored" in response.content
    old.refresh_from_db()
    assert old.is_archived
    assert Attendance.objects.get(lesson=lesson, enrollment=enrollment).status == "present"


def test_enrollment_is_not_restored_into_a_full_group(admin_client, world):  # noqa: F811
    admin = world["admin"]
    group = make_group(world, capacity=1)
    gone = Enrollment.objects.create(
        group=group,
        student=new_student("Ушедший"),
        start_date=group.start_date,
        contract_number="T-2",
    )
    gone.archive(by=admin)
    Enrollment.objects.create(
        group=group,
        student=new_student("Новый"),
        start_date=group.start_date,
        contract_number="T-3",
    )
    url = reverse("audit:restore", args=["groups.enrollment", gone.pk])
    response = admin_client.post(url, follow=True, HTTP_ACCEPT_LANGUAGE="en")
    assert response.status_code == 200
    assert b"cannot be restored" in response.content
    gone.refresh_from_db()
    assert gone.is_archived


def test_twice_restored_record_is_harmless(admin_client, world):  # noqa: F811
    admin = world["admin"]
    group = make_group(world)
    group.archive(by=admin)
    url = reverse("audit:restore", args=["groups.group", group.pk])
    assert admin_client.post(url).status_code == 302
    assert admin_client.post(url, follow=True).status_code == 200  # already back: no error
    group.refresh_from_db()
    assert not group.is_archived
