"""A student who still studies in a group is not archived (user's decision, 2026-12-01)."""

import datetime

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from apps.groups import services
from apps.students.archiving import archive_student
from apps.students.models import Student
from tests import test_groups
from tests.test_groups import START, make_group

pytestmark = pytest.mark.django_db

world = test_groups.world


@pytest.fixture
def enrolled(world):
    student = Student.objects.create(last_name="Иванов", first_name="Иван")
    group = make_group(world)
    enrollment = services.enroll(
        student, group, contract_number="LS5-598", start_date=START, by=world["manager"]
    )
    return student, enrollment


def test_service_refuses_a_student_with_an_active_enrollment(world, enrolled):
    student, _ = enrolled
    with pytest.raises(ValidationError):
        archive_student(student, by=world["manager"])
    student.refresh_from_db()
    assert not student.is_archived


def test_student_who_left_is_archived(world, enrolled):
    student, enrollment = enrolled
    services.leave(
        enrollment,
        end_date=START + datetime.timedelta(days=7),
        left_reason="Переезд",
        by=world["manager"],
    )
    assert archive_student(student, by=world["manager"])
    assert Student.all_objects.get(pk=student.pk).is_archived


def test_student_without_groups_is_archived(world):
    student = Student.objects.create(last_name="Петрова", first_name="Ольга")
    assert archive_student(student, by=world["manager"])


def test_screen_shows_the_refusal_in_russian(world, enrolled, client):
    student, _ = enrolled
    client.force_login(world["manager"])
    response = client.post(
        reverse("students:student_archive", args=[student.pk]),
        follow=True,
        HTTP_ACCEPT_LANGUAGE="ru",
    )
    assert response.status_code == 200
    text = response.content.decode()
    assert "Сначала оформите уход или перевод" in text
    student.refresh_from_db()
    assert not student.is_archived


def test_admin_archive_goes_through_the_same_rule(world, enrolled, admin_client):
    student, _ = enrolled
    admin_client.post(
        reverse("admin:students_student_changelist"),
        {"action": "archive_selected", "_selected_action": [student.pk]},
    )
    student.refresh_from_db()
    assert not student.is_archived
