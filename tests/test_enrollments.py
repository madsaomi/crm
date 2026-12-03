"""Enrollments (apps.groups): services, seats, the group / student cards and
what teachers may see of students (SPEC §4, §5.5)."""

import datetime
import pathlib
from urllib.parse import urlencode

import pytest
from django.core.exceptions import ValidationError
from django.db.models.query import QuerySet
from django.urls import reverse
from django.utils import timezone

from apps.accounts.roles import Role
from apps.catalog.models import Room
from apps.comments.models import comments_for
from apps.core.versions import record_version
from apps.groups import services
from apps.groups.models import Enrollment, EnrollmentStatus, Group, GroupStatus
from apps.groups.seats import count_enrolled, with_enrolled_count
from apps.groups.weekdays import MWF, TTS
from apps.students.models import Contact, ContactKind, Student
from tests import test_groups
from tests.test_groups import START, form_data, make_group

pytestmark = pytest.mark.django_db

PHONE = "934856080"

world = test_groups.world  # the shared fixture: branches, rooms, teachers, a manager


@pytest.fixture
def students():
    return {
        "ivan": Student.objects.create(last_name="Иванов", first_name="Иван"),
        "olga": Student.objects.create(last_name="Петрова", first_name="Ольга"),
        "timur": Student.objects.create(last_name="Сидоров", first_name="Тимур"),
    }


@pytest.fixture
def groups(world):
    return {
        "a": make_group(world),  # Aysulu, room 101, 12 seats
        "a2": make_group(world, weekdays=TTS),  # Aysulu, second group
        "b": make_group(world, teacher=world["bekzod"], room=world["room2"]),  # 8 seats
    }


def enroll(student, group, by, number="LS5-598", start=START):
    return services.enroll(student, group, contract_number=number, start_date=start, by=by)


# --- enroll ------------------------------------------------------------------


def test_enroll_creates_an_active_enrollment_with_the_actor_in_history(world, students, groups):
    enrollment = enroll(students["ivan"], groups["a"], world["manager"], number=" ls5-598 ")

    assert enrollment.status == EnrollmentStatus.ACTIVE
    assert enrollment.contract_number == "LS5-598"
    assert enrollment.start_date == START
    assert enrollment.history.get().history_user == world["manager"]
    assert count_enrolled(groups["a"]) == 1


def test_full_group_refuses_students(world, students):
    single = make_group(world, capacity=1, room=world["uni_room"], teacher=world["bekzod"])
    enroll(students["ivan"], single, world["manager"], number="A-1")

    with pytest.raises(ValidationError, match="заполнена"):
        enroll(students["olga"], single, world["manager"], number="A-2")
    assert count_enrolled(single) == 1


def test_finished_and_archived_groups_refuse_students(world, students, groups):
    finished = groups["b"]
    finished.status = GroupStatus.FINISHED
    finished.save()
    groups["a2"].archive(by=world["admin"])

    with pytest.raises(ValidationError, match="завершена"):
        enroll(students["ivan"], finished, world["manager"])
    with pytest.raises(ValidationError, match="в архиве"):
        enroll(students["ivan"], groups["a2"], world["manager"])
    assert not Enrollment.objects.exists()


def test_student_is_enrolled_once_per_group(world, students, groups):
    enroll(students["ivan"], groups["a"], world["manager"], number="A-1")

    with pytest.raises(ValidationError, match="уже учится"):
        enroll(students["ivan"], groups["a"], world["manager"], number="A-2")


def test_first_lesson_must_be_within_the_course(world, students, groups):
    with pytest.raises(ValidationError) as error:
        enroll(students["ivan"], groups["a"], world["manager"], start=START - datetime.timedelta(1))

    assert "start_date" in error.value.error_dict


def test_another_student_cannot_hold_an_active_contract_number(world, students, groups):
    enroll(students["ivan"], groups["a"], world["manager"], number="LS5-598")

    with pytest.raises(ValidationError) as error:
        enroll(students["olga"], groups["b"], world["manager"], number="ls5-598")
    assert "contract_number" in error.value.error_dict
    assert "Иванов" in str(error.value)


def test_a_number_freed_by_a_student_who_left_may_be_reused(world, students, groups):
    first = enroll(students["ivan"], groups["a"], world["manager"], number="LS5-598")
    services.leave(first, end_date=START, left_reason="Переехал", by=world["manager"])

    reused = enroll(students["olga"], groups["a"], world["manager"], number="LS5-598")

    assert reused.is_active


# --- transfer ----------------------------------------------------------------


def test_transfer_closes_the_old_enrollment_and_links_the_new_one(world, students, groups):
    old = enroll(students["ivan"], groups["a"], world["manager"], number="LS5-598")
    start = START + datetime.timedelta(days=14)

    new = services.transfer(old, groups["b"], start_date=start, by=world["manager"])

    old.refresh_from_db()
    assert old.status == EnrollmentStatus.TRANSFERRED
    assert old.end_date == start - datetime.timedelta(days=1)
    assert new.transferred_from == old
    assert new.group == groups["b"] and new.is_active and new.start_date == start
    assert new.contract_number == "LS5-598"  # the transfer chain keeps the number
    assert new.history.get().history_user == world["manager"]
    assert old.history.latest().history_user == world["manager"]


def test_transfer_may_change_the_contract_number(world, students, groups):
    old = enroll(students["ivan"], groups["a"], world["manager"])

    new = services.transfer(
        old,
        groups["b"],
        start_date=START + datetime.timedelta(days=7),
        contract_number="LS5-700",
        by=world["manager"],
    )

    assert new.contract_number == "LS5-700"


def test_transfer_refusals(world, students):
    full = make_group(world, capacity=1, room=world["uni_room"], teacher=world["bekzod"])
    source = make_group(world)
    enroll(students["olga"], full, world["manager"], number="B-1")
    moving = enroll(students["ivan"], source, world["manager"], number="A-1")
    later = START + datetime.timedelta(days=7)

    with pytest.raises(ValidationError, match="заполнена"):
        services.transfer(moving, full, start_date=later, by=world["manager"])
    with pytest.raises(ValidationError, match="уже учится"):
        services.transfer(moving, source, start_date=later, by=world["manager"])
    with pytest.raises(ValidationError) as error:
        services.transfer(moving, make_group(world, weekdays=TTS), start_date=START, by=None)
    assert "start_date" in error.value.error_dict

    moving.refresh_from_db()
    assert moving.is_active and moving.end_date is None


def test_transfer_refuses_a_group_the_student_already_studies_in(world, students, groups):
    moving = enroll(students["ivan"], groups["a"], world["manager"], number="A-1")
    enroll(students["ivan"], groups["b"], world["manager"], number="B-1")

    with pytest.raises(ValidationError, match="уже учится"):
        services.transfer(
            moving, groups["b"], start_date=START + datetime.timedelta(7), by=world["manager"]
        )
    moving.refresh_from_db()
    assert moving.is_active  # rolled back


@pytest.fixture
def locked_models(monkeypatch):
    """Records the model of every ``select_for_update()`` queryset."""
    locked = []
    original = QuerySet.select_for_update

    def spy(self, *args, **kwargs):
        locked.append(self.model)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(QuerySet, "select_for_update", spy)
    return locked


def test_enroll_and_transfer_lock_rows_before_counting_seats(
    world, students, groups, locked_models
):
    enrollment = enroll(students["ivan"], groups["a"], world["manager"])
    assert locked_models == [Student, Group]

    locked_models.clear()
    services.transfer(
        enrollment, groups["b"], start_date=START + datetime.timedelta(7), by=world["manager"]
    )
    # One order everywhere: enrollment → student → group (never the source group).
    assert locked_models == [Enrollment, Student, Group]


def test_group_save_locks_room_and_teacher_before_the_overlap_check(world, locked_models):
    group = Group(
        direction=world["kids"],
        level=world["kids56"],
        teacher=world["aysulu"],
        room=world["room"],
        weekdays=MWF,
        start_time=datetime.time(9),
        start_date=START,
        capacity=10,
        monthly_price=1,
    )

    services.save_group(group, by=world["manager"])

    assert locked_models[:2] == [Room, type(world["aysulu"])]
    assert group.history.get().history_user == world["manager"]


def test_group_save_rechecks_overlaps_under_the_lock(world):
    make_group(world)
    clash = Group(
        direction=world["kids"],
        level=world["kids56"],
        teacher=world["bekzod"],
        room=world["room"],
        weekdays=MWF,
        start_time=datetime.time(9, 30),
        start_date=START,
        capacity=10,
        monthly_price=1,
    )

    with pytest.raises(ValidationError, match="room"):
        services.save_group(clash, by=world["manager"])
    assert clash.pk is None


def test_group_form_goes_through_the_locked_save(world, client, monkeypatch):
    calls = []
    original = services.save_group
    monkeypatch.setattr(
        services, "save_group", lambda group, by: calls.append(by) or original(group, by=by)
    )
    client.force_login(world["manager"])

    response = client.post(reverse("groups:group_create"), form_data(world))

    assert response.status_code == 302
    assert calls == [world["manager"]]


# --- leave -------------------------------------------------------------------


def test_leave_requires_a_reason(world, students, groups):
    enrollment = enroll(students["ivan"], groups["a"], world["manager"])

    with pytest.raises(ValidationError) as error:
        services.leave(enrollment, end_date=START, left_reason="  ", by=world["manager"])
    assert "left_reason" in error.value.error_dict

    services.leave(enrollment, end_date=START, left_reason="Переехал", by=world["manager"])
    enrollment.refresh_from_db()
    assert enrollment.status == EnrollmentStatus.LEFT
    assert enrollment.left_reason == "Переехал" and enrollment.end_date == START
    with pytest.raises(ValidationError):
        services.leave(enrollment, end_date=START, left_reason="again", by=world["manager"])


# --- seats -------------------------------------------------------------------


def test_seats_count_only_active_enrollments(world, students, groups):
    enroll(students["ivan"], groups["a"], world["manager"], number="A-1")
    left = enroll(students["olga"], groups["a"], world["manager"], number="A-2")
    services.leave(left, end_date=START, left_reason="—", by=world["manager"])
    archived = enroll(students["timur"], groups["a"], world["manager"], number="A-3")
    archived.archive(by=world["admin"])

    assert with_enrolled_count(Group.objects.filter(pk=groups["a"].pk)).get().enrolled_count == 1


def test_list_shows_seats_and_marks_full_groups(world, students, client):
    full = make_group(world, capacity=1, room=world["uni_room"], teacher=world["bekzod"])
    free = make_group(world)
    enroll(students["ivan"], full, world["manager"], number="A-1")
    enroll(students["olga"], free, world["manager"], number="A-2")
    client.force_login(world["manager"])

    content = client.get(reverse("groups:group_list")).content.decode()

    assert "1 из 1" in content and "1 из 12" in content
    assert content.count("badge-alert") == 1
    assert "Мест нет" in content


# --- group card --------------------------------------------------------------


def card(client, group):
    return client.get(group.get_absolute_url()).content.decode()


def test_manager_sees_students_and_actions_on_the_group_card(world, students, groups, client):
    enrollment = enroll(students["ivan"], groups["a"], world["manager"])
    client.force_login(world["manager"])

    content = card(client, groups["a"])

    assert students["ivan"].get_absolute_url() in content
    assert "LS5-598" in content
    assert reverse("groups:group_enroll", args=[groups["a"].pk]) in content
    transfer = reverse("groups:group_enrollment_transfer", args=[groups["a"].pk, enrollment.pk])
    leave = reverse("groups:group_enrollment_leave", args=[groups["a"].pk, enrollment.pk])
    assert f"{transfer}?next=" in content and leave in content


def test_teacher_and_supporter_see_students_without_actions(
    world, students, groups, client, make_user
):
    enrollment = enroll(students["ivan"], groups["a"], world["manager"])
    transfer = reverse("groups:group_enrollment_transfer", args=[groups["a"].pk, enrollment.pk])

    for reader in (world["aysulu"], make_user("sup", Role.SUPPORTER)):
        client.force_login(reader)
        content = card(client, groups["a"])
        assert students["ivan"].full_name in content
        assert transfer not in content
        assert reverse("groups:group_enroll", args=[groups["a"].pk]) not in content


def test_full_group_card_offers_no_enroll_button(world, students, client):
    single = make_group(world, capacity=1, room=world["uni_room"], teacher=world["bekzod"])
    enroll(students["ivan"], single, world["manager"])
    client.force_login(world["manager"])

    content = card(client, single)

    assert reverse("groups:group_enroll", args=[single.pk]) not in content
    assert "Мест нет" in content


def test_enroll_page_enrolls_and_returns_to_the_card(world, students, groups, client):
    client.force_login(world["manager"])
    url = reverse("groups:group_enroll", args=[groups["a"].pk])

    page = client.get(url, {"q": "Петр"}).content.decode()
    assert "Петрова" in page and "Иванов" not in page

    results = client.get(url, {"student_picker": "1", "picker_q": "Иван"}).content.decode()
    assert f'data-student-id="{students["ivan"].pk}"' in results
    assert 'role="option"' in results

    response = client.post(
        url,
        {"student": students["ivan"].pk, "contract_number": "LS5-1", "start_date": "2026-09-02"},
    )

    assert response.status_code == 302
    assert response.url == groups["a"].get_absolute_url()
    enrollment = Enrollment.objects.get()
    assert enrollment.student == students["ivan"]
    assert enrollment.history.get().history_user == world["manager"]


def test_enroll_search_says_when_nothing_matches_and_offers_reset(world, students, groups, client):
    client.force_login(world["manager"])
    url = reverse("groups:group_enroll", args=[groups["a"].pk])

    found = client.get(url, {"q": "Петр"}).content.decode()
    missing = client.get(url, {"q": "Несуществующий"}).content.decode()
    plain = client.get(url).content.decode()

    # The picker always carries the message for its live search (data-message);
    # the visible note shows only after a search without matches.
    note = 'role="status">По этому запросу ученики не найдены.'
    assert note not in found
    assert note in missing
    assert "Сбросить" in missing and "Сбросить" not in plain


def test_student_picker_obeys_student_and_contact_visibility(world, students, groups, client):
    own, other, archived = students.values()
    for student in (own, other, archived):
        student.first_name = "Picker"
        student.save()
    own.institution = "School 37"
    own.grade = 8
    own.save()
    enroll(own, groups["a"], world["manager"], number="PICK-1")
    enroll(other, groups["b"], world["manager"], number="PICK-2")
    archived.archive(by=world["manager"])
    Contact.objects.create(student=own, phone=PHONE, kind=ContactKind.OWN)
    url = reverse("students:student_picker")
    own_option = f'data-student-id="{own.pk}"'
    other_option = f'data-student-id="{other.pk}"'
    archived_option = f'data-student-id="{archived.pk}"'

    assert client.get(url, {"picker_q": "Picker"}).status_code == 302
    client.force_login(world["aysulu"])
    matches = client.get(url, {"picker_q": "Picker"}).content.decode()
    assert own_option in matches and other_option not in matches and archived_option not in matches
    assert "School 37" in matches
    assert own_option not in client.get(url, {"picker_q": PHONE}).content.decode()

    client.force_login(world["manager"])
    matches = client.get(url, {"picker_q": "Picker"}).content.decode()
    assert own_option in matches and other_option in matches and archived_option not in matches
    phone_matches = client.get(url, {"picker_q": PHONE}).content.decode()
    assert own_option in phone_matches and PHONE not in phone_matches

    enroll_url = reverse("groups:group_enroll", args=[groups["a"].pk])
    matches = client.get(enroll_url, {"student_picker": "1", "picker_q": "Picker"}).content.decode()
    assert other_option in matches and own_option not in matches and archived_option not in matches


def test_transfer_page_suggests_a_start_after_the_current_one(world, students, groups, client):
    later = timezone.localdate() + datetime.timedelta(days=10)
    enrollment = enroll(students["ivan"], groups["a"], world["manager"], start=later)
    client.force_login(world["manager"])
    url = reverse("groups:group_enrollment_transfer", args=[groups["a"].pk, enrollment.pk])

    initial = client.get(url).context["form"].initial["start_date"]

    assert initial == later + datetime.timedelta(days=1)


def test_enroll_page_shows_the_full_group_refusal(world, students, client):
    single = make_group(world, capacity=1, room=world["uni_room"], teacher=world["bekzod"])
    enroll(students["ivan"], single, world["manager"])
    client.force_login(world["manager"])

    response = client.post(
        reverse("groups:group_enroll", args=[single.pk]),
        {"student": students["olga"].pk, "contract_number": "X-1", "start_date": "2026-09-02"},
    )

    assert response.status_code == 200
    assert "мест" in response.content.decode().lower()
    assert count_enrolled(single) == 1


def test_transfer_page_offers_open_groups_with_seats(world, students, groups, client):
    full = make_group(
        world, capacity=1, room=world["uni_room"], teacher=world["bekzod"], weekdays=TTS
    )
    enroll(students["olga"], full, world["manager"], number="B-1")
    enrollment = enroll(students["ivan"], groups["a"], world["manager"], number="A-1")
    client.force_login(world["manager"])
    url = reverse("groups:group_enrollment_transfer", args=[groups["a"].pk, enrollment.pk])

    form = client.get(url).context["form"]
    assert set(form.fields["group"].queryset) == {groups["a2"], groups["b"]}
    assert form.initial["contract_number"] == "A-1"

    next_url = students["ivan"].get_absolute_url()
    response = client.post(
        f"{url}?next={next_url}",
        {
            "group": groups["b"].pk,
            "start_date": "2026-09-09",
            "contract_number": "A-1",
            "record_version": form.initial["record_version"],
        },
    )

    assert response.status_code == 302 and response.url == next_url
    assert Enrollment.objects.get(group=groups["b"]).transferred_from == enrollment


def test_leave_page_requires_a_reason(world, students, groups, client):
    enrollment = enroll(students["ivan"], groups["a"], world["manager"])
    client.force_login(world["manager"])
    url = reverse("groups:group_enrollment_leave", args=[groups["a"].pk, enrollment.pk])

    assert client.post(url, {"end_date": "2026-09-10", "left_reason": ""}).status_code == 200
    response = client.post(
        url,
        {
            "end_date": "2026-09-10",
            "left_reason": "Переехал",
            "record_version": record_version(enrollment),
        },
    )

    assert response.status_code == 302
    enrollment.refresh_from_db()
    assert enrollment.status == EnrollmentStatus.LEFT
    # A closed enrollment has no transfer / leave pages any more.
    assert client.get(url).status_code == 404


def test_enrollment_pages_are_for_managers(world, students, groups, client):
    enrollment = enroll(students["ivan"], groups["a"], world["manager"])
    client.force_login(world["aysulu"])

    assert client.get(reverse("groups:group_enroll", args=[groups["a"].pk])).status_code == 403
    url = reverse("groups:group_enrollment_leave", args=[groups["a"].pk, enrollment.pk])
    assert client.post(url, {"end_date": "2026-09-10", "left_reason": "x"}).status_code == 403


def test_next_lesson_date(world):
    group = make_group(world)  # MWF from Tuesday 2026-09-01

    assert group.next_lesson_on_or_after(START) == datetime.date(2026, 9, 2)
    assert group.next_lesson_on_or_after(datetime.date(2026, 9, 4)) == datetime.date(2026, 9, 4)
    assert group.next_lesson_on_or_after(datetime.date(2026, 1, 1)) == datetime.date(2026, 9, 2)


# --- student card «Groups» ---------------------------------------------------


def test_student_card_lists_the_students_groups(world, students, groups, client):
    enroll(students["ivan"], groups["a"], world["manager"], number="A-1")
    enroll(students["ivan"], groups["b"], world["manager"], number="B-1")
    client.force_login(world["manager"])

    content = client.get(students["ivan"].get_absolute_url()).content.decode()

    assert 'id="student-groups"' in content
    assert groups["a"].get_absolute_url() in content and groups["b"].get_absolute_url() in content
    assert "B-1" in content


def test_teacher_sees_only_their_groups_on_the_student_card(world, students, groups, client):
    enroll(students["ivan"], groups["a"], world["manager"], number="A-1")
    enroll(students["ivan"], groups["b"], world["manager"], number="B-1")
    client.force_login(world["aysulu"])

    content = client.get(students["ivan"].get_absolute_url()).content.decode()

    assert groups["a"].get_absolute_url() in content
    assert groups["b"].get_absolute_url() not in content and "B-1" not in content


def test_manager_transfers_and_marks_as_left_from_the_student_card(
    world, students, groups, client
):
    ivan = students["ivan"]
    current = enroll(ivan, groups["a"], world["manager"], number="A-1")
    former = enroll(ivan, groups["b"], world["manager"], number="B-1")
    services.leave(former, end_date=START, left_reason="—", by=world["manager"])
    student_url = ivan.get_absolute_url()
    transfer = reverse("groups:group_enrollment_transfer", args=[groups["a"].pk, current.pk])
    leave = reverse("groups:group_enrollment_leave", args=[groups["a"].pk, current.pk])
    client.force_login(world["manager"])

    content = client.get(student_url).content.decode()

    # The actions come back to the student card, not to the group card.
    assert f"{transfer}?next={student_url}" in content
    assert f"{leave}?next={student_url}" in content
    assert "Перевести" in content and "Отчислить" in content
    # A former enrollment has nothing left to change.
    former_leave = reverse("groups:group_enrollment_leave", args=[groups["b"].pk, former.pk])
    assert former_leave not in content

    response = client.post(
        f"{leave}?next={student_url}",
        {
            "end_date": "2026-09-10",
            "left_reason": "Переехал",
            "record_version": record_version(current),
        },
    )

    assert response.status_code == 302 and response.url == student_url
    current.refresh_from_db()
    assert current.status == EnrollmentStatus.LEFT


def test_teacher_and_supporter_change_nothing_from_the_student_card(
    world, students, groups, client, make_user
):
    ivan = students["ivan"]
    enrollment = enroll(ivan, groups["a"], world["manager"])
    transfer = reverse("groups:group_enrollment_transfer", args=[groups["a"].pk, enrollment.pk])
    pick = reverse("groups:student_enroll", args=[ivan.pk])

    for reader in (world["aysulu"], make_user("sup", Role.SUPPORTER)):
        client.force_login(reader)
        content = client.get(ivan.get_absolute_url()).content.decode()
        assert groups["a"].get_absolute_url() in content
        assert transfer not in content and pick not in content
        assert client.get(pick).status_code == 403


def test_student_card_offers_enroll_in_a_group(world, students, groups, client):
    from apps.groups.student_card import student_groups_region

    ivan = students["ivan"]
    client.force_login(world["manager"])

    content = client.get(ivan.get_absolute_url()).content.decode()

    assert reverse("groups:student_enroll", args=[ivan.pk]) in content
    assert "Зачислить в группу" in content
    # An archived student is enrolled nowhere: no button for them.
    ivan.archive(by=world["manager"])
    assert student_groups_region(ivan, world["manager"]).context["enroll_url"] is None


def test_enroll_from_the_student_card_picks_a_group_then_goes_to_its_enroll_page(
    world, students, groups, client
):
    ivan = students["ivan"]
    enroll(ivan, groups["a"], world["manager"], number="A-1")
    full = make_group(
        world, capacity=1, room=world["uni_room"], teacher=world["bekzod"], weekdays=TTS
    )
    enroll(students["olga"], full, world["manager"], number="F-1")
    groups["a2"].status = GroupStatus.FINISHED
    groups["a2"].save()
    url = reverse("groups:student_enroll", args=[ivan.pk])
    client.force_login(world["manager"])

    page = client.get(url)

    # Not the group Ivan studies in, not a full one, not a finished one.
    assert set(page.context["form"].fields["group"].queryset) == {groups["b"]}
    assert "Зачисление: Иванов" in page.content.decode()
    assert client.post(url, {"group": groups["a"].pk}).status_code == 200

    response = client.post(url, {"group": groups["b"].pk})

    query = urlencode({"student": ivan.pk, "next": ivan.get_absolute_url()})
    assert response.status_code == 302
    assert response.url == reverse("groups:group_enroll", args=[groups["b"].pk]) + "?" + query
    assert not Enrollment.objects.filter(group=groups["b"]).exists()
    enroll_page = client.get(response.url)
    assert enroll_page.context["form"].initial["student"] == ivan.pk


# --- teachers and students ---------------------------------------------------


@pytest.fixture
def class_of_aysulu(world, students, groups):
    """Ivan studies with Aysulu (twice), Olga with Bekzod, Timur left Aysulu."""
    enroll(students["ivan"], groups["a"], world["manager"], number="A-1")
    enroll(students["ivan"], groups["a2"], world["manager"], number="A-2")
    enroll(students["olga"], groups["b"], world["manager"], number="B-1")
    gone = enroll(students["timur"], groups["a"], world["manager"], number="A-3")
    services.leave(gone, end_date=START, left_reason="—", by=world["manager"])
    for student in students.values():
        Contact.objects.create(student=student, phone=PHONE, kind=ContactKind.OWN)
    return students


def listed(client, **params):
    response = client.get(reverse("students:student_list"), params)
    return [row["object"] for row in response.context["rows"]]


def test_teacher_reads_only_their_active_students(world, class_of_aysulu, client):
    ivan, olga, timur = (class_of_aysulu[k] for k in ("ivan", "olga", "timur"))
    client.force_login(world["aysulu"])

    assert listed(client) == [ivan]  # once, although in two of her groups
    assert client.get(ivan.get_absolute_url()).status_code == 200
    assert client.get(olga.get_absolute_url()).status_code == 404
    assert client.get(timur.get_absolute_url()).status_code == 404
    assert listed(client, q="Петрова") == []


def test_teacher_comments_only_on_their_students(world, class_of_aysulu, client):
    ivan, olga = class_of_aysulu["ivan"], class_of_aysulu["olga"]
    client.force_login(world["aysulu"])

    def add(student):
        url = reverse("students:student_comment_add", args=[student.pk])
        return client.post(url, {"comment-text": "Молодец"})

    assert add(olga).status_code == 404
    assert add(ivan).status_code == 302
    assert comments_for(ivan).get().author == world["aysulu"]
    assert not comments_for(olga).exists()


def test_teacher_never_sees_phones(world, class_of_aysulu, client):
    ivan = class_of_aysulu["ivan"]
    client.force_login(world["aysulu"])

    card_page = client.get(ivan.get_absolute_url())
    content = card_page.content.decode()
    assert "485 60 80" not in content and PHONE not in content
    assert 'id="contacts-title"' not in content
    assert all("Contact" not in entry.subject for entry in card_page.context["history"])
    assert not any("Контакт" in entry.subject for entry in card_page.context["history"])

    list_page = client.get(reverse("students:student_list")).content.decode()
    assert "485 60 80" not in list_page
    assert listed(client, q=PHONE) == []
    assert listed(client, q="93 485") == []


def test_manager_still_sees_and_searches_phones(world, class_of_aysulu, client):
    client.force_login(world["manager"])

    assert "93 485 60 80" in client.get(class_of_aysulu["ivan"].get_absolute_url()).content.decode()
    assert len(listed(client, q=PHONE)) == 3


def test_teacher_cannot_add_or_edit_their_students(world, class_of_aysulu, client):
    client.force_login(world["aysulu"])
    ivan = class_of_aysulu["ivan"]

    assert client.get(reverse("students:student_create")).status_code == 403
    assert client.get(reverse("students:student_update", args=[ivan.pk])).status_code == 403


def test_teachers_see_no_students_without_a_registered_rule(world, class_of_aysulu):
    from apps.students import policy

    previous = policy.reset_teacher_student_scope()
    try:
        assert not policy.visible_students(Student.objects.all(), world["aysulu"]).exists()
    finally:
        policy.register_teacher_student_scope(previous)


def test_students_app_does_not_import_groups():
    students_dir = pathlib.Path(__file__).resolve().parent.parent / "apps" / "students"
    offenders = [
        path.name
        for path in students_dir.rglob("*.py")
        if "apps.groups" in path.read_text(encoding="utf-8")
    ]
    assert offenders == []


# --- review iteration 2 ------------------------------------------------------


def test_archived_student_is_neither_enrolled_nor_transferred(world, students, groups):
    """S4-API-027."""
    ivan = students["ivan"]
    enrollment = enroll(ivan, groups["a"], world["manager"], number="A-1")
    ivan.archive(by=world["admin"])

    with pytest.raises(ValidationError) as error:
        enroll(ivan, groups["b"], world["manager"], number="B-1")
    assert "student" in error.value.error_dict

    with pytest.raises(ValidationError) as error:
        services.transfer(
            enrollment, groups["b"], start_date=START + datetime.timedelta(7), by=world["manager"]
        )
    assert "student" in error.value.error_dict
    enrollment.refresh_from_db()
    assert enrollment.is_active


def test_group_edit_locks_the_group_and_keeps_a_seat_per_student(
    world, students, groups, locked_models
):
    """S4-OOD-022 / S4-CA-021."""
    group = groups["a"]
    enroll(students["ivan"], group, world["manager"], number="A-1")
    enroll(students["olga"], group, world["manager"], number="A-2")
    locked_models.clear()

    group.capacity = 1
    with pytest.raises(ValidationError) as error:
        services.save_group(group, by=world["manager"])
    assert "capacity" in error.value.error_dict
    assert locked_models == [Group]  # refused before the schedule locks

    locked_models.clear()
    group.capacity = 2
    services.save_group(group, by=world["manager"])
    assert locked_models == [Group, Room, type(world["aysulu"])]
    group.refresh_from_db()
    assert group.capacity == 2


def test_group_form_refuses_fewer_seats_than_students(world, students, groups, client):
    """S4-OOD-022: the refusal lands on the form's capacity field."""
    group = groups["a"]
    enroll(students["ivan"], group, world["manager"], number="A-1")
    enroll(students["olga"], group, world["manager"], number="A-2")
    client.force_login(world["manager"])

    response = client.post(
        reverse("groups:group_update", args=[group.pk]),
        {**form_data(world, capacity=1), "record_version": record_version(group)},
    )

    assert response.status_code == 200
    assert "capacity" in response.context["form"].errors
    group.refresh_from_db()
    assert group.capacity == 12


def test_group_with_students_is_not_archived(world, students, groups, client):
    """S4-OOD-021 / S4-API-028."""
    group = groups["a"]
    enrollment = enroll(students["ivan"], group, world["manager"])
    client.force_login(world["manager"])
    url = reverse("groups:group_archive", args=[group.pk])

    response = client.post(url, follow=True)
    group.refresh_from_db()
    assert not group.is_archived
    assert "сначала переведите или отчислите" in response.content.decode()

    services.leave(enrollment, end_date=START, left_reason="—", by=world["manager"])
    client.post(url)
    group.refresh_from_db()
    assert group.is_archived
    assert group.archived_by == world["manager"]


def test_group_restore_locks_room_and_teacher(world, groups, locked_models):
    """S4-OOD-021 / S4-CA-020."""
    group = groups["b"]
    group.archive(by=world["admin"])
    locked_models.clear()

    assert services.restore_group(group, by=world["admin"])

    assert locked_models == [Group, Room, type(world["aysulu"])]
    assert not group.is_archived


def test_group_restore_is_refused_when_the_slot_was_taken(world, groups, client):
    """S4-API-028: the restore screen goes through the locked service."""
    group = groups["b"]
    group.archive(by=world["admin"])
    make_group(world, teacher=world["bekzod"], room=world["uni_room"])  # Bekzod busy again
    client.force_login(world["admin"])

    client.post(reverse("groups:group_restore", args=[group.pk]))

    group.refresh_from_db()
    assert group.is_archived


def test_phone_search_must_be_decided_by_the_caller():
    """S4-CA-023 / S4-API-031: no default that silently searches phones."""
    from apps.students.search import student_search_condition

    with pytest.raises(TypeError):
        student_search_condition(PHONE)


def test_teacher_student_scope_cannot_be_replaced():
    """S4-API-029."""
    from django.core.exceptions import ImproperlyConfigured

    from apps.groups.policy import teacher_students
    from apps.students import policy

    policy.register_teacher_student_scope(teacher_students)  # the same rule again: fine
    with pytest.raises(ImproperlyConfigured):
        policy.register_teacher_student_scope(lambda teacher: Student.objects.all())


def test_teacher_scope_rule_can_only_narrow(world, class_of_aysulu):
    """S4-API-029: a rule that joins still yields each student once, within the queryset."""
    from apps.students import policy

    previous = policy.reset_teacher_student_scope()
    try:
        policy.register_teacher_student_scope(
            lambda teacher: Student.objects.filter(enrollments__isnull=False)
        )
        narrowed = Student.objects.filter(last_name="Иванов")
        assert list(policy.visible_students(narrowed, world["aysulu"])) == [class_of_aysulu["ivan"]]
    finally:
        policy.reset_teacher_student_scope()
        policy.register_teacher_student_scope(previous)


def test_region_withholds_fields_per_reader(world, students, groups):
    """S4-API-030."""
    from apps.groups.student_card import student_groups_region

    content = student_groups_region(students["ivan"], world["aysulu"])

    assert "monthly_price" in content.withheld_fields[Group]
    assert "contract_number" in content.withheld_fields[Enrollment]
    assert student_groups_region(students["ivan"], world["manager"]).withheld_fields == {}


def test_student_card_history_includes_archived_enrollments(world, students, groups, client):
    """S4-OOD-023."""
    enrollment = enroll(students["ivan"], groups["a"], world["manager"])
    enrollment.archive(by=world["admin"])
    client.force_login(world["manager"])

    history = client.get(students["ivan"].get_absolute_url()).context["history"]

    assert any(entry.action == "archived" and "Иванов" in entry.subject for entry in history)


def test_transfer_history_names_the_previous_enrollment_without_its_group(
    world, students, groups, client
):
    """S4-CA-022."""
    old = enroll(students["ivan"], groups["b"], world["manager"], number="A-1")
    services.transfer(old, groups["a"], start_date=datetime.date(2026, 9, 8), by=world["manager"])
    client.force_login(world["aysulu"])  # teaches the new group only

    history = client.get(groups["a"].get_absolute_url()).context["history"]

    changes = [c for e in history for c in e.changes if c.label == "Переведён из"]
    assert [c.new for c in changes] == ["Иванов Иван · 01.09.2026"]


def test_save_new_maps_only_the_duplicate_constraint(world, students, groups, monkeypatch):
    """S4-CA-024: any other integrity error propagates."""
    from django.db import IntegrityError

    def broken_save(self, *args, **kwargs):
        raise IntegrityError("some other constraint")

    monkeypatch.setattr(Enrollment, "save_as", broken_save)

    with pytest.raises(IntegrityError):
        enroll(students["ivan"], groups["a"], world["manager"])


def test_enrollment_refusal_takes_a_keyword(groups):
    """S4-API-033."""
    with pytest.raises(TypeError):
        groups["a"].enrollment_refusal(0)
    assert groups["a"].enrollment_refusal(enrolled=0) is None


# --- contract numbers are not for teachers (SPEC §4) --------------------------


def test_teacher_sees_no_contract_numbers_on_either_card(world, students, groups, client):
    enroll(students["ivan"], groups["a"], world["manager"], number="LS5-598")
    client.force_login(world["aysulu"])

    for url in (groups["a"].get_absolute_url(), students["ivan"].get_absolute_url()):
        response = client.get(url)
        content = response.content.decode()
        assert "LS5-598" not in content
        labels = [c.label for e in response.context["history"] for c in e.changes]
        assert "Номер договора" not in labels
        assert any("Зачисление" in e.subject for e in response.context["history"])


def test_teacher_history_hides_a_changed_contract_number(world, students, groups, client):
    enrollment = enroll(students["ivan"], groups["a"], world["manager"], number="LS5-598")
    enrollment.contract_number = "LS5-599"
    enrollment.save_as(world["manager"])

    client.force_login(world["aysulu"])
    for url in (groups["a"].get_absolute_url(), students["ivan"].get_absolute_url()):
        content = client.get(url).content.decode()
        assert "LS5-598" not in content and "LS5-599" not in content

    client.force_login(world["manager"])
    content = client.get(groups["a"].get_absolute_url()).content.decode()
    assert "LS5-598 → LS5-599" in content


def test_supporters_managers_and_admins_see_contract_numbers(
    world, students, groups, client, make_user
):
    enroll(students["ivan"], groups["a"], world["manager"], number="LS5-598")

    for reader in (world["manager"], make_user("sup", Role.SUPPORTER), world["admin"]):
        client.force_login(reader)
        assert "LS5-598" in card(client, groups["a"])
        assert "LS5-598" in client.get(students["ivan"].get_absolute_url()).content.decode()


# --- review iteration 3 ------------------------------------------------------


@pytest.fixture
def superuser(make_user):
    return make_user("root", Role.ADMIN, is_staff=True, is_superuser=True)


def _admin_action(client, action, objects):
    from django.contrib.admin import helpers

    return client.post(
        reverse("admin:groups_group_changelist"),
        {"action": action, helpers.ACTION_CHECKBOX_NAME: [o.pk for o in objects]},
        follow=True,
    )


def _admin_group_data(group, **overrides):
    data = {
        "record_version": record_version(group),
        "direction": group.direction_id,
        "level": group.level_id,
        "teacher": group.teacher_id,
        "room": group.room_id,
        "weekdays": group.weekdays,
        "start_time": "09:00",
        "duration_minutes": group.duration_minutes,
        "start_date": "2026-09-01",
        "capacity": group.capacity,
        "monthly_price": group.monthly_price,
        "status": group.status,
        "note": "",
    }
    data.update(overrides)
    return data


def test_admin_cannot_archive_a_group_with_students(world, students, groups, client, superuser):
    """S4-OOD-027: the admin's archive action and delete page use services.archive_group."""
    group = groups["a"]
    enroll(students["ivan"], group, world["manager"])
    client.force_login(superuser)

    response = _admin_action(client, "archive_selected", [group])
    assert "сначала переведите или отчислите" in response.content.decode()
    # The delete page refuses too (the enrollments are protected rows).
    client.post(reverse("admin:groups_group_delete", args=[group.pk]), {"post": "yes"})

    group.refresh_from_db()
    assert not group.is_archived

    _admin_action(client, "archive_selected", [groups["b"]])  # no students: archived
    groups["b"].refresh_from_db()
    assert groups["b"].is_archived


def test_admin_restore_goes_through_the_locked_service(
    world, groups, client, superuser, monkeypatch
):
    """S4-OOD-027."""
    calls = []
    original = services.restore_group
    monkeypatch.setattr(
        services, "restore_group", lambda group, by: calls.append(by) or original(group, by=by)
    )
    group = groups["b"]
    group.archive(by=world["admin"])
    client.force_login(superuser)

    _admin_action(client, "restore_selected", [group])

    group.refresh_from_db()
    assert not group.is_archived
    assert calls == [superuser]


def test_admin_save_goes_through_save_group(world, students, groups, client, superuser):
    """S4-OOD-027: fewer seats than students is refused in the admin too."""
    group = groups["a"]
    enroll(students["ivan"], group, world["manager"], number="A-1")
    enroll(students["olga"], group, world["manager"], number="A-2")
    client.force_login(superuser)
    url = reverse("admin:groups_group_change", args=[group.pk])

    response = client.post(url, _admin_group_data(group, capacity=1), follow=True)

    assert "мест не может быть меньше" in response.content.decode()
    group.refresh_from_db()
    assert group.capacity == 12

    client.post(url, _admin_group_data(group, note="from admin"))
    group.refresh_from_db()
    assert group.note == "from admin"
    assert group.history.latest().history_user == superuser


def test_admin_enrollments_are_read_only(world, students, groups, client, superuser):
    """S4-OOD-027."""
    enrollment = enroll(students["ivan"], groups["a"], world["manager"])
    client.force_login(superuser)

    assert client.get(reverse("admin:groups_enrollment_add")).status_code == 403
    change_url = reverse("admin:groups_enrollment_change", args=[enrollment.pk])
    assert client.get(change_url).status_code == 200  # view only
    client.post(change_url, {"contract_number": "HACK-1"})
    delete_url = reverse("admin:groups_enrollment_delete", args=[enrollment.pk])
    assert client.post(delete_url, {"post": "yes"}).status_code == 403

    enrollment.refresh_from_db()
    assert enrollment.contract_number == "LS5-598" and not enrollment.is_archived


def test_stale_edit_does_not_bring_an_archived_group_back(world, groups):
    """S4-OOD-028 / S4-CA-025."""
    stale = Group.objects.get(pk=groups["b"].pk)  # a form loaded before the archive
    Group.objects.get(pk=stale.pk).archive(by=world["admin"])
    stale.note = "edited meanwhile"

    with pytest.raises(ValidationError, match="в архиве"):
        services.save_group(stale, by=world["manager"])

    current = Group.all_objects.get(pk=stale.pk)
    assert current.is_archived and current.note == ""


def test_group_edit_writes_only_its_own_fields(world, groups):
    """S4-OOD-028: the archive columns are not part of an edit."""
    group = groups["a"]
    group.archived_by = world["admin"]  # stray in-memory value
    group.note = "edited"

    services.save_group(group, by=world["manager"])

    saved = Group.all_objects.get(pk=group.pk)
    assert saved.note == "edited" and saved.archived_by is None and not saved.is_archived


def test_withheld_fields_must_not_be_a_bare_string(world, groups):
    """S4-API-036."""
    from apps.ui.history import history_entries
    from apps.ui.views import _merge_withheld

    with pytest.raises(TypeError):
        history_entries(groups["a"], withheld={Group: "monthly_price"})
    with pytest.raises(TypeError):
        _merge_withheld({Group: "monthly_price"})
    assert _merge_withheld({Group: ("a",)}, {Group: frozenset({"b"})}) == {
        Group: frozenset({"a", "b"})
    }


def test_active_excludes_archived_rows_on_every_manager(world, students, groups):
    """S4-OOD-029."""
    enrollment = enroll(students["ivan"], groups["a"], world["manager"])
    enrollment.archive(by=world["admin"])

    assert not Enrollment.all_objects.active().exists()
    assert Enrollment.all_objects.filter(pk=enrollment.pk).exists()


def test_teacher_scope_of_the_wrong_model_is_refused(world):
    """S4-API-039."""
    from django.core.exceptions import ImproperlyConfigured

    from apps.students import policy

    previous = policy.reset_teacher_student_scope()
    try:
        policy.register_teacher_student_scope(lambda teacher: Group.objects.all())
        with pytest.raises(ImproperlyConfigured):
            policy.visible_students(Student.objects.all(), world["aysulu"])
    finally:
        policy.reset_teacher_student_scope()
        policy.register_teacher_student_scope(previous)


def test_contract_visibility_policy(world, make_user):
    from apps.groups.policy import can_see_contracts

    assert can_see_contracts(world["manager"]) and can_see_contracts(world["admin"])
    assert can_see_contracts(make_user("sup", Role.SUPPORTER))
    assert not can_see_contracts(world["aysulu"])
