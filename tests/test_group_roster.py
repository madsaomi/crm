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


# --- money columns and the feed --------------------------------------------------------


def test_money_columns_for_managers_only(world, client):
    response = roster(world, client, "manager")
    manager = response.context["enrollments"]
    assert [str(c.label) for c in manager.extra_columns] == ["За месяц", "Баланс"]
    client.force_login(world["aysulu"])
    teacher = client.get(response.wsgi_request.path).context["enrollments"]
    assert teacher.extra_columns == ()


def test_feed_merges_comments_and_batches_changes(world, client):
    import datetime as dt

    from apps.ui.activity import Note, build_activity
    from apps.ui.history import Action, HistoryEntry

    at = dt.datetime(2026, 12, 2, 10, 45, tzinfo=dt.UTC)

    def entry(seconds, label="Lesson"):
        return HistoryEntry(
            at=at + dt.timedelta(seconds=seconds),
            actor=None,
            action=Action.CREATED,
            subject=f"{label} · x",
            changes=(),
            record_label="x",
            model_label=label,
        )

    days = build_activity(
        [Note(at=at + dt.timedelta(minutes=30), author="Ann", payload="hi")],
        [entry(i) for i in range(13)] + [entry(0, "Comment")],
        hidden_kinds=["Comment"],
    )
    [day] = days
    assert [item.kind for item in day.items] == ["note", "change"]
    assert day.items[1].count == 13


def test_group_card_shows_the_feed_instead_of_a_history_card(world, client):
    html = roster(world, client, "manager").content.decode()
    assert 'id="group-activity"' in html
    assert 'id="history-title"' not in html
