"""Applications (the waiting list, SPEC §5.3): the model and its statuses,
test scores, group matching by direction / level / seats / preferences, the
role × action matrix, phones, comments, the student card region and enrolling
from an application.

September 2026 (Mon/Wed/Fri) is the month of the groups.
"""

import datetime
from unittest.mock import AsyncMock
from urllib.parse import urlencode

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.accounts.roles import Role
from apps.catalog.models import Branch, Direction, Level, Room
from apps.core.versions import record_version
from apps.groups import events
from apps.groups.models import Enrollment, Group, GroupStatus
from apps.groups.services import archive_group, enroll, save_group
from apps.groups.weekdays import MWF, TTS, to_mask
from apps.realtime import publish
from apps.realtime.topics import topic_for
from apps.students.models import Contact, ContactKind, Student
from apps.waitlist import links, services
from apps.waitlist.card_regions import student_applications_region
from apps.waitlist.hooks import mark_application_enrolled
from apps.waitlist.matching import (
    BRANCH_MISMATCH,
    DAYS_MISMATCH,
    TIME_MISMATCH,
    matching_groups,
)
from apps.waitlist.models import Application, ApplicationStatus, TestScore
from apps.waitlist.policy import can_see_phones
from apps.waitlist.realtime import LIST_TOPIC, MATCHING_TOPIC

pytestmark = pytest.mark.django_db

D = datetime.date
T = datetime.time
SEPTEMBER = D(2026, 9, 1)
OCTOBER = D(2026, 12, 31)


@pytest.fixture
def world(make_user):
    branch = Branch.objects.create(name="Сараев")
    other_branch = Branch.objects.create(name="Юнусабад")
    direction = Direction.objects.create(name="IELTS")
    other_direction = Direction.objects.create(name="Math")
    level = Level.objects.create(direction=direction, name="Pre")
    other_level = Level.objects.create(direction=direction, name="5.5")
    foreign_level = Level.objects.create(direction=other_direction, name="Basic")
    room = Room.objects.create(branch=branch, name="101", capacity=12)
    other_room = Room.objects.create(branch=other_branch, name="202", capacity=12)
    teacher = make_user("aysulu", Role.TEACHER, first_name="Aysulu")
    manager = make_user("mgr", Role.MANAGER, first_name="Dilnoza")
    admin = make_user("boss", Role.ADMIN)
    supporter = make_user("sup", Role.SUPPORTER)
    counter = iter(range(100, 10_000))

    def make_group(**fields):
        values = {
            "direction": direction,
            "level": level,
            "teacher": teacher,
            "room": room,
            "weekdays": MWF,
            "start_time": T(9, 0),
            "duration_minutes": 90,
            "start_date": SEPTEMBER,
            "end_date": OCTOBER,
            "capacity": 8,
            "monthly_price": 690_000,
            "responsible_manager": manager,
        }
        values.update(fields)
        return save_group(Group(**values), by=manager)

    def make_student(last="Иванов", first="Тимур", **extra):
        return Student.objects.create(last_name=last, first_name=first, **extra)

    def make_application(**fields):
        student = fields.pop("student", None) or make_student()
        values = {
            "student": student,
            "direction": direction,
        }
        values.update(fields)
        return services.save_application(Application(**values), by=manager)

    def enrol(who, group, number=None, start=None):
        return enroll(
            who,
            group,
            contract_number=number or f"LS-{next(counter)}",
            start_date=start or D(2026, 9, 2),
            by=manager,
        )

    return {
        "branch": branch,
        "other_branch": other_branch,
        "direction": direction,
        "other_direction": other_direction,
        "level": level,
        "other_level": other_level,
        "foreign_level": foreign_level,
        "room": room,
        "other_room": other_room,
        "teacher": teacher,
        "manager": manager,
        "admin": admin,
        "supporter": supporter,
        "group": make_group,
        "student": make_student,
        "application": make_application,
        "enrol": enrol,
    }


def ready_application(w, **fields):
    """An application for a fresh student, waiting for a group."""
    fields.setdefault("days", MWF)
    fields.setdefault("status", ApplicationStatus.WAITING)
    return w["application"](**fields)


def test_save_application_locks_in_the_project_order(world, locked_models):
    locked_models.clear()

    world["application"]()

    locked_models.assert_in_order()


# --- the model ---------------------------------------------------------------------


def test_new_application_is_new_and_active(world):
    application = world["application"]()
    assert application.status == ApplicationStatus.NEW
    assert application.is_active
    assert application.is_enrolled is False


def test_declined_requires_a_reason(world):
    with pytest.raises(ValidationError) as raised:
        world["application"](status=ApplicationStatus.DECLINED)
    assert "status_reason" in raised.value.message_dict


def test_postponed_requires_a_reason_and_a_call_back_date(world):
    with pytest.raises(ValidationError) as raised:
        world["application"](status=ApplicationStatus.POSTPONED, status_reason="Уехал")
    assert "contact_after" in raised.value.message_dict
    application = world["application"](
        status=ApplicationStatus.POSTPONED,
        status_reason="Уехал",
        contact_after=D(2027, 1, 10),
    )
    assert application.contact_after == D(2027, 1, 10)


def test_moving_on_drops_the_reason_and_the_call_back_date(world):
    application = world["application"](
        status=ApplicationStatus.POSTPONED,
        status_reason="Уехал",
        contact_after=D(2027, 1, 10),
    )
    application.status = ApplicationStatus.TESTED
    services.save_application(application, by=world["manager"])
    application.refresh_from_db()
    assert application.status_reason == ""
    assert application.contact_after is None


def test_level_must_belong_to_the_direction(world):
    with pytest.raises(ValidationError) as raised:
        world["application"](level=world["foreign_level"])
    assert "level" in raised.value.message_dict


def test_time_range_must_be_ordered(world):
    with pytest.raises(ValidationError) as raised:
        world["application"](time_from=T(12, 0), time_to=T(10, 0))
    assert "time_to" in raised.value.message_dict


def test_enrolled_status_needs_an_enrollment(world):
    with pytest.raises(ValidationError) as raised:
        world["application"](status=ApplicationStatus.ENROLLED)
    assert "status" in raised.value.message_dict


def test_an_archived_student_cannot_get_an_application(world):
    """S9-09"""
    student = world["student"]()
    student.archive(by=world["manager"])
    with pytest.raises(ValidationError) as raised:
        world["application"](student=student)
    assert "student" in raised.value.message_dict


def test_test_score_rules(world):
    application = world["application"]()
    TestScore(application=application, name="Grammar", score=16, max_score=50).full_clean()
    with pytest.raises(ValidationError) as raised:
        TestScore(application=application, name="", score=1, max_score=1).full_clean()
    assert "name" in raised.value.message_dict
    with pytest.raises(ValidationError) as raised:
        TestScore(application=application, name="Grammar", score=60, max_score=50).full_clean()
    assert "max_score" in raised.value.message_dict
    with pytest.raises(ValidationError):
        TestScore(application=application, name="Grammar", score=-1, max_score=50).full_clean()
    with pytest.raises(ValidationError):
        TestScore(application=application, name="Grammar", score=0, max_score=0).full_clean()


def test_scores_label_lists_results(world):
    application = world["application"]()
    TestScore.objects.create(application=application, name="Grammar", score=16, max_score=50)
    TestScore.objects.create(application=application, name="Speaking", score=8, max_score=10)
    assert application.scores_label == "Grammar 16/50, Speaking 8/10"


# --- matching ----------------------------------------------------------------------


def test_matching_keeps_the_same_direction_only(world):
    wanted = world["group"](start_time=T(9, 0))
    world["group"](
        direction=world["other_direction"],
        level=world["foreign_level"],
        start_time=T(11, 0),
    )
    application = ready_application(world)
    assert [match.group for match in matching_groups(application)] == [wanted]


def test_matching_filters_by_the_level(world):
    wanted = world["group"](level=world["level"], start_time=T(9, 0))
    world["group"](level=world["other_level"], start_time=T(11, 0))
    application = ready_application(world, level=world["level"])
    assert [match.group for match in matching_groups(application)] == [wanted]


def test_matching_excludes_full_finished_and_archived_groups(world):
    free = world["group"](start_time=T(9, 0))
    full = world["group"](capacity=1, start_time=T(11, 0))
    world["enrol"](world["student"](), full)
    finished = world["group"](status=GroupStatus.FINISHED, start_time=T(13, 0))
    archived = world["group"](start_time=T(15, 0))
    archive_group(archived, by=world["manager"])
    application = ready_application(world)
    matched = {match.group.pk for match in matching_groups(application)}
    assert matched == {free.pk}
    assert full.pk not in matched
    assert finished.pk not in matched
    assert archived.pk not in matched


def test_strict_branch_filters_and_desirable_branch_only_marks(world):
    at_home = world["group"](room=world["room"], start_time=T(9, 0))
    elsewhere = world["group"](room=world["other_room"], start_time=T(11, 0))
    application = ready_application(world, branch=world["branch"], branch_strict=True)
    assert [match.group for match in matching_groups(application)] == [at_home]
    application.branch_strict = False
    matches = matching_groups(application)
    assert [match.group for match in matches] == [stay for stay in (at_home, elsewhere)]
    notes = {match.group.pk: match.notes for match in matches}
    assert notes[elsewhere.pk] == (BRANCH_MISMATCH,)
    assert notes[at_home.pk] == ()


def test_strict_days_filter_and_desirable_days_mark(world):
    wanted = world["group"](weekdays=MWF, start_time=T(9, 0))
    other = world["group"](weekdays=TTS, start_time=T(11, 0))
    weekend = world["group"](weekdays=to_mask([0, 5]), start_time=T(13, 0))
    application = ready_application(world, days=MWF, days_strict=True)
    assert [match.group for match in matching_groups(application)] == [wanted]
    application.days_strict = False
    matches = matching_groups(application)
    assert {match.group.pk for match in matches} == {wanted.pk, other.pk, weekend.pk}
    notes = {match.group.pk: match.notes for match in matches}
    assert notes[wanted.pk] == ()
    assert notes[other.pk] == (DAYS_MISMATCH,)
    assert notes[weekend.pk] == (DAYS_MISMATCH,)


def test_strict_time_filters_and_desirable_time_marks(world):
    early = world["group"](start_time=T(9, 0))
    wanted = world["group"](start_time=T(11, 0))
    application = ready_application(world, time_from=T(10, 0), time_to=T(12, 0), time_strict=True)
    assert [match.group for match in matching_groups(application)] == [wanted]
    application.time_strict = False
    matches = matching_groups(application)
    assert {match.group.pk for match in matches} == {early.pk, wanted.pk}
    notes = {match.group.pk: match.notes for match in matches}
    assert notes[wanted.pk] == ()
    assert notes[early.pk] == (TIME_MISMATCH,)


def test_full_matches_come_before_partial_ones(world):
    partial = world["group"](room=world["other_room"], start_time=T(9, 0))
    full = world["group"](room=world["room"], start_time=T(11, 0))
    application = ready_application(world, branch=world["branch"])
    matches = matching_groups(application)
    assert [match.group for match in matches] == [full, partial]
    assert matches[0].is_full_match
    assert not matches[1].is_full_match


def test_matching_uses_one_query_whatever_the_number_of_groups(world):
    world["group"](start_time=T(9, 0))
    world["group"](start_time=T(11, 0))
    world["group"](start_time=T(13, 0))
    application = ready_application(world)
    with CaptureQueriesContext(connection) as queries:
        matching_groups(application)
    assert len(queries) == 1


def test_matching_excludes_groups_whose_course_has_ended(world):
    """S9-04: a group past its end date takes no new students."""
    today = timezone.localdate()
    day = datetime.timedelta(days=1)
    world["group"](start_date=today - 90 * day, end_date=today - day, start_time=T(9, 0))
    running = world["group"](start_date=today - day, end_date=today, start_time=T(11, 0))
    future = world["group"](start_date=today + 30 * day, end_date=None, start_time=T(13, 0))
    application = ready_application(world)
    assert {match.group.pk for match in matching_groups(application)} == {running.pk, future.pk}


def test_strict_branch_and_strict_days_filter_together(world):
    """S9-09: both strict preferences must hold."""
    wanted = world["group"](room=world["room"], weekdays=MWF, start_time=T(9, 0))
    world["group"](room=world["room"], weekdays=TTS, start_time=T(11, 0))
    world["group"](room=world["other_room"], weekdays=MWF, start_time=T(13, 0))
    application = ready_application(
        world, branch=world["branch"], branch_strict=True, days=MWF, days_strict=True
    )
    assert [match.group for match in matching_groups(application)] == [wanted]


def test_a_strict_time_works_with_one_bound(world):
    """S9-09: ``from`` alone and ``to`` alone are both honoured."""
    early = world["group"](start_time=T(9, 0))
    late = world["group"](start_time=T(13, 0))
    application = ready_application(world, time_from=T(10, 0), time_strict=True)
    assert [match.group for match in matching_groups(application)] == [late]
    application.time_from = None
    application.time_to = T(10, 0)
    assert [match.group for match in matching_groups(application)] == [early]
    application.time_strict = False
    matches = matching_groups(application)
    assert {match.group.pk for match in matches} == {early.pk, late.pk}
    notes = {match.group.pk: match.notes for match in matches}
    assert notes[early.pk] == ()
    assert notes[late.pk] == (TIME_MISMATCH,)


def test_an_application_without_a_level_matches_every_level(world):
    """S9-09"""
    pre = world["group"](level=world["level"], start_time=T(9, 0))
    upper = world["group"](level=world["other_level"], start_time=T(11, 0))
    application = ready_application(world)
    assert {match.group.pk for match in matching_groups(application)} == {pre.pk, upper.pk}


# --- enrolling from an application -------------------------------------------------


def _enroll_post(world, application, group, *, number="LS-77"):
    return {
        "student": application.student_id,
        "contract_number": number,
        "start_date": "2026-09-02",
    }


def test_enrolling_from_an_application_marks_it_enrolled(world, client):
    group = world["group"]()
    application = ready_application(world)
    client.force_login(world["manager"])
    url = links.enroll_url(application, group.pk)
    page = client.get(url)
    assert page.status_code == 200
    assert page.context["form"].initial["student"] == application.student_id
    response = client.post(url, _enroll_post(world, application, group))
    assert response.status_code == 302
    assert response.url == application.get_absolute_url()
    application.refresh_from_db()
    assert application.status == ApplicationStatus.ENROLLED
    assert application.enrollment is not None
    assert application.enrollment.group_id == group.pk


def test_a_full_group_refuses_and_leaves_the_application_waiting(world, client):
    group = world["group"](capacity=1)
    world["enrol"](world["student"](last="Другой"), group)
    application = ready_application(world)
    client.force_login(world["manager"])
    response = client.post(
        links.enroll_url(application, group.pk), _enroll_post(world, application, group)
    )
    assert response.status_code == 200
    application.refresh_from_db()
    assert application.status == ApplicationStatus.WAITING
    assert application.enrollment_id is None
    assert not Enrollment.objects.filter(student=application.student, group=group).exists()


def _post_enroll(world, client, url, application, group, *, number="LS-78"):
    return client.post(url, _enroll_post(world, application, group, number=number))


@pytest.mark.parametrize("raw", ["abc", "", "999999"])
def test_the_hook_ignores_a_bad_application_reference(world, client, raw):
    """S9-02: a hand-edited ``?application=`` must not block the enrollment."""
    group = world["group"]()
    application = ready_application(world)
    client.force_login(world["manager"])
    url = f"{reverse('groups:group_enroll', args=[group.pk])}?{urlencode({'application': raw})}"
    assert _post_enroll(world, client, url, application, group).status_code == 302
    application.refresh_from_db()
    assert application.status == ApplicationStatus.WAITING
    assert Enrollment.objects.filter(student=application.student, group=group).active().exists()


def test_the_hook_ignores_another_students_application(world, client):
    """S9-02"""
    group = world["group"]()
    foreign = ready_application(world, student=world["student"](last="Чужой"))
    application = ready_application(world)
    client.force_login(world["manager"])
    enrollment_url = reverse("groups:group_enroll", args=[group.pk])
    url = f"{enrollment_url}?{urlencode({'application': foreign.pk})}"
    assert _post_enroll(world, client, url, application, group).status_code == 302
    foreign.refresh_from_db()
    application.refresh_from_db()
    assert foreign.status == ApplicationStatus.WAITING
    assert application.status == ApplicationStatus.WAITING


def test_the_hook_ignores_an_archived_application(world, client):
    """S9-02: the enrollment is a fact; a stale application is not undone."""
    group = world["group"]()
    application = ready_application(world)
    services.archive_application(application, by=world["manager"])
    client.force_login(world["manager"])
    response = _post_enroll(
        world, client, links.enroll_url(application, group.pk), application, group
    )
    assert response.status_code == 302
    application.refresh_from_db()
    assert application.is_archived
    assert application.status == ApplicationStatus.WAITING
    assert Enrollment.objects.filter(student=application.student, group=group).active().exists()


@pytest.mark.parametrize(
    ("status", "extra"),
    [
        (ApplicationStatus.DECLINED, {"status_reason": "Не пришёл"}),
        (ApplicationStatus.POSTPONED, {"status_reason": "Уехал", "contact_after": D(2027, 1, 10)}),
    ],
)
def test_the_hook_does_not_change_a_finished_application(world, client, status, extra):
    """S9-01, S9-02: only an application still being worked on becomes enrolled."""
    group = world["group"]()
    application = ready_application(world, status=status, **extra)
    client.force_login(world["manager"])
    response = _post_enroll(
        world, client, links.enroll_url(application, group.pk), application, group
    )
    assert response.status_code == 302
    application.refresh_from_db()
    assert application.status == status
    assert application.enrollment_id is None
    assert Enrollment.objects.filter(student=application.student, group=group).active().exists()


def test_an_enrolled_application_is_not_relinked(world, client):
    """S9-01, S9-02: a second enrollment of the same student does not move the link."""
    group = world["group"](start_time=T(9, 0))
    other_group = world["group"](start_time=T(11, 0))
    application = ready_application(world)
    first = world["enrol"](application.student, group)
    services.mark_enrolled(application, first, by=world["manager"])
    client.force_login(world["manager"])
    response = _post_enroll(
        world, client, links.enroll_url(application, other_group.pk), application, other_group
    )
    assert response.status_code == 302
    application.refresh_from_db()
    assert application.status == ApplicationStatus.ENROLLED
    assert application.enrollment_id == first.pk


def test_the_hook_refuses_a_group_in_another_direction(world, client):
    """S9-01, S9-02"""
    group = world["group"](direction=world["other_direction"], level=world["foreign_level"])
    application = ready_application(world)
    client.force_login(world["manager"])
    response = _post_enroll(
        world, client, links.enroll_url(application, group.pk), application, group
    )
    assert response.status_code == 302
    application.refresh_from_db()
    assert application.status == ApplicationStatus.WAITING
    assert application.enrollment_id is None


def test_mark_enrolled_twice_with_the_same_enrollment_is_a_no_op(world):
    """S9-02: idempotency."""
    application = ready_application(world)
    enrollment = world["enrol"](application.student, world["group"]())
    services.mark_enrolled(application, enrollment, by=world["manager"])
    again = services.mark_enrolled(application, enrollment, by=world["manager"])
    assert again.status == ApplicationStatus.ENROLLED
    assert again.enrollment_id == enrollment.pk


def test_a_listener_error_rolls_the_enrollment_back(world, client, monkeypatch):
    """S9-02: listeners run inside the enrollment transaction."""
    group = world["group"]()
    application = ready_application(world)

    def boom(request, enrollment):
        raise RuntimeError("listener failed")

    monkeypatch.setattr(events, "_listeners", [*events._listeners, boom])
    client.force_login(world["manager"])
    with pytest.raises(RuntimeError):
        _post_enroll(world, client, links.enroll_url(application, group.pk), application, group)
    assert not Enrollment.objects.filter(student=application.student, group=group).exists()
    application.refresh_from_db()
    assert application.status == ApplicationStatus.WAITING


def test_the_hook_ignores_a_reader(world, rf):
    """S9-01: only who may change the waiting list marks an application enrolled."""
    application = ready_application(world)
    enrollment = world["enrol"](application.student, world["group"]())
    request = rf.get("/", {"application": application.pk})
    request.user = world["supporter"]
    mark_application_enrolled(request, enrollment)
    application.refresh_from_db()
    assert application.status == ApplicationStatus.WAITING


def test_enrolling_from_an_application_returns_to_next(world, client):
    """S9-02: ``?next=`` is the page to come back to after enrolling."""
    group = world["group"]()
    application = ready_application(world)
    client.force_login(world["manager"])
    next_url = reverse("waitlist:application_list")
    query = urlencode(
        {
            "student": application.student_id,
            "application": application.pk,
            "next": next_url,
        }
    )
    url = f"{reverse('groups:group_enroll', args=[group.pk])}?{query}"
    response = _post_enroll(world, client, url, application, group)
    assert response.status_code == 302
    assert response.url == next_url


# --- rights ------------------------------------------------------------------------


def _detail_url(application):
    return reverse("waitlist:application_detail", args=[application.pk])


def test_role_matrix_for_the_list_and_the_card(world, client):
    application = ready_application(world)
    for user, expected in (
        (world["admin"], 200),
        (world["manager"], 200),
        (world["supporter"], 200),
        (world["teacher"], 403),
    ):
        client.force_login(user)
        assert client.get(reverse("waitlist:application_list")).status_code == expected
        assert client.get(_detail_url(application)).status_code == expected


def test_role_matrix_for_creating_and_editing(world, client):
    application = ready_application(world)
    for user, expected in (
        (world["admin"], 200),
        (world["manager"], 200),
        (world["supporter"], 403),
        (world["teacher"], 403),
    ):
        client.force_login(user)
        assert client.get(reverse("waitlist:application_create")).status_code == expected
        assert (
            client.get(reverse("waitlist:application_update", args=[application.pk])).status_code
            == expected
        )


def test_archiving_is_for_admin_and_manager_and_restoring_for_admin_only(world, client):
    application = ready_application(world)
    client.force_login(world["supporter"])
    assert (
        client.post(reverse("waitlist:application_archive", args=[application.pk])).status_code
        == 403
    )
    client.force_login(world["manager"])
    assert (
        client.post(reverse("waitlist:application_archive", args=[application.pk])).status_code
        == 302
    )
    application.refresh_from_db()
    assert application.is_archived
    assert (
        client.post(reverse("waitlist:application_restore", args=[application.pk])).status_code
        == 403
    )
    client.force_login(world["admin"])
    assert (
        client.post(reverse("waitlist:application_restore", args=[application.pk])).status_code
        == 302
    )
    application.refresh_from_db()
    assert not application.is_archived


def test_phone_is_shown_only_to_who_sees_contacts(world, client, monkeypatch):
    application = ready_application(world)
    Contact.objects.create(student=application.student, kind=ContactKind.OWN, phone="+998901234567")
    client.force_login(world["manager"])
    page = client.get(reverse("waitlist:application_list"))
    assert "90 123 45 67" in page.content.decode()
    monkeypatch.setattr("apps.waitlist.views.can_see_phones", lambda user: False)
    page = client.get(reverse("waitlist:application_list"))
    assert "90 123 45 67" not in page.content.decode()


def test_policy_hides_phones_from_a_teacher(world):
    assert can_see_phones(world["manager"]) is True
    assert can_see_phones(world["supporter"]) is True
    assert can_see_phones(world["teacher"]) is False


# --- comments and the student card -------------------------------------------------


def test_a_manager_comments_on_an_application(world, client):
    application = ready_application(world)
    client.force_login(world["manager"])
    response = client.post(
        reverse("waitlist:application_comment_add", args=[application.pk]),
        {"comment-text": "Перезвонить в среду"},
    )
    assert response.status_code == 302
    page = client.get(_detail_url(application))
    assert "Перезвонить в среду" in page.content.decode()


def test_a_supporter_reads_but_does_not_comment(world, client):
    application = ready_application(world)
    client.force_login(world["supporter"])
    response = client.post(
        reverse("waitlist:application_comment_add", args=[application.pk]),
        {"comment-text": "Тихо"},
    )
    assert response.status_code == 403


def test_a_supporter_sees_matching_without_the_enroll_button(world, client):
    group = world["group"]()
    application = ready_application(world)
    client.force_login(world["supporter"])
    content = client.get(_detail_url(application)).content.decode()
    assert group.name in content
    assert reverse("groups:group_enroll", args=[group.pk]) not in content
    client.force_login(world["manager"])
    manager_content = client.get(_detail_url(application)).content.decode()
    assert reverse("groups:group_enroll", args=[group.pk]) in manager_content


def test_the_student_card_lists_applications_for_the_waitlist_roles(world):
    student = world["student"]()
    application = world["application"](student=student)
    region = student_applications_region(student, world["manager"])
    assert region is not None
    assert region.context["applications"] == [application]
    assert student_applications_region(student, world["teacher"]) is None


def test_the_student_card_region_is_rendered(world, client):
    student = world["student"]()
    world["application"](student=student)
    client.force_login(world["manager"])
    page = client.get(student.get_absolute_url())
    assert "IELTS" in page.content.decode()
    assert reverse("waitlist:application_create") in page.content.decode()


# --- the form with test results ----------------------------------------------------


def _form_data(world, student, **fields):
    data = {
        "student": student.pk,
        "direction": world["direction"].pk,
        "level": "",
        "branch": "",
        "branch_strict": "",
        "days_pattern": "mwf",
        "weekdays": [],
        "days_strict": "",
        "time_from": "",
        "time_to": "",
        "time_strict": "",
        "constraints": "",
        "status": ApplicationStatus.WAITING,
        "status_reason": "",
        "contact_after": "",
        "scores-TOTAL_FORMS": "1",
        "scores-INITIAL_FORMS": "0",
        "scores-MIN_NUM_FORMS": "0",
        "scores-MAX_NUM_FORMS": "1000",
        "scores-0-name": "Grammar",
        "scores-0-score": "16",
        "scores-0-max_score": "50",
    }
    data.update(fields)
    return data


def test_the_form_saves_the_application_with_its_scores(world, client):
    student = world["student"]()
    client.force_login(world["manager"])
    url = reverse("waitlist:application_create")
    page = client.get(url, {"student": student.pk}).content.decode()
    assert 'role="combobox"' in page
    assert f'<option value="{student.pk}" selected>' in page
    assert reverse("students:student_picker") in page

    response = client.post(url, _form_data(world, student))
    assert response.status_code == 302
    application = Application.objects.get(student=student)
    assert application.days == MWF
    assert [str(score) for score in application.scores.all()] == ["Grammar 16/50"]


def test_the_form_archives_a_removed_score(world, client):
    application = ready_application(world)
    score = TestScore.objects.create(
        application=application, name="Grammar", score=16, max_score=50
    )
    client.force_login(world["manager"])
    data = _form_data(world, application.student, status=ApplicationStatus.WAITING)
    data.update(
        {
            "scores-TOTAL_FORMS": "1",
            "scores-INITIAL_FORMS": "1",
            "scores-0-id": str(score.pk),
            "scores-0-name": "Grammar",
            "scores-0-score": "16",
            "scores-0-max_score": "50",
            "scores-0-DELETE": "on",
            "record_version": record_version(application),
            "scores-0-record_version": record_version(score),
        }
    )
    response = client.post(reverse("waitlist:application_update", args=[application.pk]), data)
    assert response.status_code == 302
    score.refresh_from_db()
    assert score.is_archived


def test_live_application_fragments_follow_scores_and_seats(world, client, monkeypatch):
    application = ready_application(world)
    group = world["group"](capacity=1)
    monkeypatch.setattr(timezone, "localdate", lambda: SEPTEMBER)
    client.force_login(world["manager"])
    path = application.get_absolute_url()

    def fragment(path, target):
        response = client.get(
            path, headers={"HX-Request": "true", "HX-Target": target, "X-CRM-Live": "1"}
        )
        assert response.status_code == 200
        assert response["Cache-Control"] == "private, no-store"
        return response.content.decode()

    assert f'data-presence-topic="{topic_for(application)}"' in client.get(path).content.decode()
    assert group.get_absolute_url() in fragment(path, "application-matching")
    assert "16/50" not in fragment(path, "application-details")
    data = _form_data(world, application.student, record_version=record_version(application))
    response = client.post(reverse("waitlist:application_update", args=[application.pk]), data)
    assert response.status_code == 302
    assert "16/50" in fragment(path, "application-details")
    assert "Grammar" in fragment(reverse("waitlist:application_list"), "live-list")

    world["enrol"](world["student"](), group)
    assert group.get_absolute_url() not in fragment(path, "application-matching")


def test_application_and_seats_publish_only_on_commit(
    world, monkeypatch, django_capture_on_commit_callbacks
):
    group = world["group"]()
    application = ready_application(world)
    send = AsyncMock()
    monkeypatch.setattr(publish.get_channel_layer(), "group_send", send)

    def enroll_application():
        enrollment = world["enrol"](application.student, group)
        services.mark_enrolled(application, enrollment, by=world["manager"])

    with django_capture_on_commit_callbacks(execute=True):
        with pytest.raises(ValueError), transaction.atomic():
            enroll_application()
            raise ValueError("rollback")
    assert not send.called
    application.refresh_from_db()
    assert application.is_active

    with django_capture_on_commit_callbacks(execute=True):
        enroll_application()
        assert not send.called
    assert {topic_for(application), LIST_TOPIC, MATCHING_TOPIC} <= {
        call.args[0] for call in send.await_args_list
    }


def test_an_enrolled_application_keeps_its_status_and_link(world, client):
    """S9-07: the status of an enrolled application is read-only."""
    group = world["group"]()
    application = ready_application(world)
    enrollment = world["enrol"](application.student, group)
    services.mark_enrolled(application, enrollment, by=world["manager"])
    client.force_login(world["manager"])
    data = _form_data(world, application.student, status=ApplicationStatus.WAITING)
    application.refresh_from_db()
    data["record_version"] = record_version(application)
    response = client.post(reverse("waitlist:application_update", args=[application.pk]), data)
    assert response.status_code == 302
    application.refresh_from_db()
    assert application.status == ApplicationStatus.ENROLLED
    assert application.enrollment_id == enrollment.pk


# --- list and queries --------------------------------------------------------------


def test_link_helpers_build_the_screen_addresses(world):
    application = ready_application(world)

    assert links.update_url(application.pk) == reverse(
        "waitlist:application_update", args=[application.pk]
    )
    assert links.archive_url(application.pk) == reverse(
        "waitlist:application_archive", args=[application.pk]
    )
    assert links.restore_url(application.pk) == reverse(
        "waitlist:application_restore", args=[application.pk]
    )


def test_the_list_shows_active_applications_by_default(world, client):
    active = ready_application(world)
    declined = world["application"](
        student=world["student"](last="Петров"),
        status=ApplicationStatus.DECLINED,
        status_reason="Не пришёл",
    )
    client.force_login(world["manager"])
    page = client.get(reverse("waitlist:application_list"))
    content = page.content.decode()
    assert str(active.student) in content
    assert str(declined.student) not in content
    page = client.get(reverse("waitlist:application_list"), {"status": "declined"})
    assert str(declined.student) in page.content.decode()


def test_the_list_query_count_does_not_grow_with_rows(world, client):
    def count_queries():
        with CaptureQueriesContext(connection) as queries:
            response = client.get(reverse("waitlist:application_list"))
            assert response.status_code == 200
        return len(queries)

    client.force_login(world["manager"])
    ready_application(world)
    assert client.get(reverse("waitlist:application_list")).status_code == 200  # warm caches
    one = count_queries()
    for _ in range(4):
        ready_application(world)
    assert count_queries() == one


def test_the_card_query_count_does_not_grow_with_matching_groups(world, client, make_user):
    """S9-03: rooms, branches and teachers come with the candidates."""
    application = ready_application(world)
    client.force_login(world["manager"])
    assert client.get(_detail_url(application)).status_code == 200  # warm caches

    def count_queries():
        with CaptureQueriesContext(connection) as queries:
            assert client.get(_detail_url(application)).status_code == 200
        return len(queries)

    world["group"](start_time=T(9, 0))
    one = count_queries()
    for index, start in enumerate((T(11, 0), T(13, 0), T(15, 0), T(17, 0)), start=1):
        room = Room.objects.create(
            branch=Branch.objects.create(name=f"Филиал {index}"),
            name=f"{index}00",
            capacity=10,
        )
        teacher = make_user(f"teacher{index}", Role.TEACHER, first_name=f"T{index}")
        world["group"](room=room, teacher=teacher, start_time=start)
    assert count_queries() == one


def test_the_matching_table_shows_the_branch_and_the_room_once(world, client):
    """S9-08: a room already prints its branch."""
    group = world["group"]()
    application = ready_application(world)
    client.force_login(world["manager"])
    content = client.get(_detail_url(application)).content.decode()
    assert f"<td>{group.room}</td>" in content
    assert f"{group.room.branch} · {group.room.branch}" not in content


def test_the_contact_after_filter_lists_due_call_backs(world, client):
    """S9-09: due today or earlier, postponed applications included."""
    today = timezone.localdate()
    day = datetime.timedelta(days=1)
    due = world["application"](
        student=world["student"](last="Вчерашний"),
        status=ApplicationStatus.POSTPONED,
        status_reason="Позже",
        contact_after=today - day,
    )
    now = world["application"](
        student=world["student"](last="Сегодняшний"),
        status=ApplicationStatus.POSTPONED,
        status_reason="Позже",
        contact_after=today,
    )
    later = world["application"](
        student=world["student"](last="Поздний"),
        status=ApplicationStatus.POSTPONED,
        status_reason="Позже",
        contact_after=today + 10 * day,
    )
    client.force_login(world["manager"])
    content = client.get(reverse("waitlist:application_list"), {"contact": "due"}).content.decode()
    assert str(due.student) in content
    assert str(now.student) in content
    assert str(later.student) not in content


def test_the_list_phone_prefers_own_then_mother_then_father(world, client):
    """S9-08: not just the first contact."""
    student = world["student"]()
    father = Contact.objects.create(student=student, kind=ContactKind.FATHER, phone="+998901111111")
    mother = Contact.objects.create(student=student, kind=ContactKind.MOTHER, phone="+998902222222")
    own = Contact.objects.create(student=student, kind=ContactKind.OWN, phone="+998903333333")
    ready_application(world, student=student)
    client.force_login(world["manager"])
    url = reverse("waitlist:application_list")

    assert own.phone_display in client.get(url).content.decode()
    own.archive(by=world["manager"])
    assert mother.phone_display in client.get(url).content.decode()
    mother.archive(by=world["manager"])
    content = client.get(url).content.decode()
    assert father.phone_display in content
    assert mother.phone_display not in content


@pytest.mark.parametrize("role", ["manager", "supporter"])
def test_the_list_phone_is_tap_to_call(world, client, role):
    """Calling an applicant back from a phone needs no trip to the card."""
    student = world["student"]()
    Contact.objects.create(student=student, kind=ContactKind.MOTHER, phone="934856080")
    ready_application(world, student=student)
    client.force_login(world[role])

    content = client.get(reverse("waitlist:application_list")).content.decode()

    assert '<a href="tel:+998934856080" class="link whitespace-nowrap tabular-nums">' in content
    assert "93 485 60 80</a>" in content


def test_a_teacher_has_no_way_into_the_waitlist(world, client):
    """S9-09: 403 on every change, no header link."""
    application = ready_application(world)
    client.force_login(world["teacher"])
    assert client.get(reverse("waitlist:application_list")).status_code == 403
    assert client.get(reverse("waitlist:application_create")).status_code == 403
    assert (
        client.get(reverse("waitlist:application_update", args=[application.pk])).status_code == 403
    )
    assert (
        client.post(reverse("waitlist:application_archive", args=[application.pk])).status_code
        == 403
    )
    assert (
        client.post(
            reverse("waitlist:application_comment_add", args=[application.pk]),
            {"comment-text": "Нет"},
        ).status_code
        == 403
    )
    content = client.get(reverse("students:student_list")).content.decode()
    assert reverse("waitlist:application_list") not in content
    client.force_login(world["manager"])
    content = client.get(reverse("students:student_list")).content.decode()
    assert reverse("waitlist:application_list") in content


def test_the_form_puts_the_student_from_the_query_string(world, client):
    """S9-09: a link from the student card picks the student."""
    student = world["student"]()
    client.force_login(world["manager"])
    page = client.get(reverse("waitlist:application_create"), {"student": student.pk})
    assert page.status_code == 200
    assert page.context["form"].initial["student"] == student.pk


def test_the_board_shows_columns_card_age_and_menu(world, client, monkeypatch):
    real_localdate = timezone.localdate
    monkeypatch.setattr(
        timezone,
        "localdate",
        lambda value=None: (
            SEPTEMBER + datetime.timedelta(days=5) if value is None else real_localdate(value)
        ),
    )
    application = world["application"](
        branch=world["branch"],
        level=world["level"],
        days=MWF,
        time_from=T(9, 0),
        time_to=T(12, 0),
    )
    Application.objects.filter(pk=application.pk).update(
        created_at=timezone.make_aware(datetime.datetime(2026, 9, 1, 10, 0))
    )
    client.force_login(world["manager"])
    response = client.get(reverse("waitlist:application_board"), HTTP_ACCEPT_LANGUAGE="en")
    assert response.status_code == 200
    content = response.content.decode()
    assert len(response.context["columns"]) == 6
    assert 'class="board-column-title"' in content
    assert 'class="board-empty"' in content
    assert application.student.full_name in content
    assert application.direction_level_label in content
    assert application.preferences_label in content
    assert "5 days" in content
    move_url = reverse("waitlist:application_move", args=[application.pk])
    assert f'data-move-url="{move_url}"' in content
    assert f'id="board-card-{application.pk}-trigger"' in content
