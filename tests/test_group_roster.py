"""The group card laid out like the group's tab of the centre's sheet: the
numbered list of students, former students under their own heading, phones
only for who may see contacts, and the long history folded."""

import datetime

from apps.groups.services import enroll, leave
from apps.students.models import Contact, ContactKind, Student
from tests import test_groups
from tests.test_groups import make_group

world = test_groups.world

START = datetime.date(2026, 9, 1)


def add_student(world, group, last, first, phone, number):
    student = Student(last_name=last, first_name=first, institution="37 school")
    student.save_as(world["admin"])
    Contact(student=student, kind=ContactKind.MOTHER, phone=phone).save_as(world["admin"])
    return enroll(
        student, group, contract_number=f"LS5-{number}", start_date=START, by=world["admin"]
    )


def roster(world, client, user):
    group = make_group(world, start_date=START, capacity=10)
    add_student(world, group, "Яковлев", "Ян", "901112233", 1)
    add_student(world, group, "Абдуллаев", "Али", "902223344", 2)
    gone = add_student(world, group, "Миронова", "Мира", "903334455", 3)
    leave(
        gone, end_date=START + datetime.timedelta(days=20), left_reason="Moved", by=world["admin"]
    )
    client.force_login(world[user])
    response = client.get(group.get_absolute_url())
    assert response.status_code == 200
    return response


def test_current_students_are_numbered_by_name_and_former_ones_follow(world, client):
    response = roster(world, client, "manager")
    table = response.context["enrollments"]
    assert [row.subject for row in table.active_rows] == ["Абдуллаев Али", "Яковлев Ян"]
    assert [row.subject for row in table.former_rows] == ["Миронова Мира"]
    html = response.content.decode()
    assert html.index("Абдуллаев") < html.index("Яковлев") < html.index("Ушли из группы")
    assert html.index("Ушли из группы") < html.index("Миронова") and "Moved" in html


def test_manager_sees_phones_and_contracts(world, client):
    html = roster(world, client, "manager").content.decode()
    assert "90 222 33 44" in html or "902223344" in html
    assert "LS5-2" in html


def test_teacher_sees_no_phones_or_contracts(world, client):
    response = roster(world, client, "aysulu")
    assert not response.context["enrollments"].show_contacts
    html = response.content.decode()
    for secret in ("902223344", "90 222 33 44", "LS5-2"):
        assert secret not in html


def test_group_history_is_folded(world, client):
    html = roster(world, client, "manager").content.decode()
    assert '<details class="card card-padded history-fold">' in html
