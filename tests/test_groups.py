"""Groups (apps.groups): rules, schedule overlaps, scoping and screens."""

import datetime

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from apps.accounts.roles import Role
from apps.catalog.models import Branch, Direction, Level, Room
from apps.comments.models import Comment, comments_for
from apps.core.money import format_sum
from apps.groups.forms import GroupForm
from apps.groups.models import Group, GroupStatus
from apps.groups.weekdays import MWF, TTS, DaysPattern, Weekday, days_label, to_mask
from apps.ui.history import history_entries

pytestmark = pytest.mark.django_db

START = datetime.date(2026, 9, 1)


@pytest.fixture
def world(make_user):
    saraev = Branch.objects.create(name="Сараев")
    univer = Branch.objects.create(name="Универ")
    kids = Direction.objects.create(name="Kids English")
    ielts = Direction.objects.create(name="IELTS")
    return {
        "saraev": saraev,
        "univer": univer,
        "room": Room.objects.create(branch=saraev, name="101", capacity=12),
        "room2": Room.objects.create(branch=saraev, name="102", capacity=8),
        "uni_room": Room.objects.create(branch=univer, name="A1", capacity=10),
        "kids": kids,
        "ielts": ielts,
        "kids56": Level.objects.create(direction=kids, name="Kids 5-6"),
        "band5": Level.objects.create(direction=ielts, name="Band 5"),
        "aysulu": make_user("aysulu", Role.TEACHER, first_name="Aysulu", last_name="Karimova"),
        "bekzod": make_user("bekzod", Role.TEACHER, first_name="Bekzod"),
        "manager": make_user("mgr", Role.MANAGER, first_name="Dilnoza"),
        "admin": make_user("boss", Role.ADMIN),
    }


def make_group(world, **overrides) -> Group:
    fields = {
        "direction": world["kids"],
        "level": world["kids56"],
        "teacher": world["aysulu"],
        "room": world["room"],
        "weekdays": MWF,
        "start_time": datetime.time(9, 0),
        "duration_minutes": 90,
        "start_date": START,
        "capacity": None,
        "monthly_price": 690_000,
    }
    fields.update(overrides)
    group = Group(**fields)
    group.full_clean()
    group.save()
    return group


def candidate(world, **overrides) -> Group:
    fields = {
        "direction": world["kids"],
        "level": world["kids56"],
        "teacher": world["bekzod"],
        "room": world["room2"],
        "weekdays": MWF,
        "start_time": datetime.time(9, 0),
        "duration_minutes": 90,
        "start_date": START,
        "monthly_price": 690_000,
    }
    fields.update(overrides)
    return Group(**fields)


def errors_of(group: Group) -> dict:
    with pytest.raises(ValidationError) as caught:
        group.full_clean()
    return caught.value.message_dict


# --- weekdays and the derived name -----------------------------------------


def test_weekday_quick_picks():
    assert to_mask([Weekday.MONDAY, Weekday.WEDNESDAY, Weekday.FRIDAY]) == MWF
    assert to_mask([Weekday.TUESDAY, Weekday.THURSDAY, Weekday.SATURDAY]) == TTS
    assert DaysPattern.MWF.mask == MWF and DaysPattern.TTS.mask == TTS
    assert days_label(MWF) == "MWF"
    assert days_label(TTS) == "TTS"
    assert days_label(to_mask([Weekday.MONDAY, Weekday.SUNDAY])) == "Пн/Вс"


def test_display_name_is_derived(world):
    group = make_group(world)

    assert str(group) == "Aysulu · Kids 5-6 · MWF 09:00"
    assert group.end_time == datetime.time(10, 30)
    assert group.monthly_price_display == "690 000 сум"
    assert format_sum(1_250_000) == "1 250 000 сум"


# --- field rules ------------------------------------------------------------


def test_capacity_defaults_to_room_capacity(world):
    group = make_group(world, capacity=None)

    assert group.capacity == 12


@pytest.mark.parametrize(("capacity", "ok"), [(1, True), (12, True), (13, False), (0, False)])
def test_capacity_bounds(world, capacity, ok):
    group = candidate(world, room=world["room"], capacity=capacity)
    if ok:
        group.full_clean()
    else:
        assert "capacity" in errors_of(group)


def test_level_must_belong_to_direction(world):
    group = candidate(world, direction=world["ielts"], level=world["kids56"])

    assert "level" in errors_of(group)


def test_teacher_and_manager_roles_are_checked(world):
    group = candidate(world, teacher=world["manager"], responsible_manager=world["aysulu"])

    errors = errors_of(group)
    assert "teacher" in errors
    assert "responsible_manager" in errors


def test_course_cannot_end_before_it_starts(world):
    group = candidate(world, end_date=START - datetime.timedelta(days=1))

    assert "end_date" in errors_of(group)


# --- overlaps ---------------------------------------------------------------


def test_room_clash_names_the_group(world):
    existing = make_group(world)

    errors = errors_of(candidate(world, room=world["room"], start_time=datetime.time(10, 0)))

    assert str(existing) in errors["room"][0]


def test_teacher_clash_across_branches(world):
    existing = make_group(world)

    errors = errors_of(candidate(world, teacher=world["aysulu"], room=world["uni_room"]))

    assert "room" not in errors
    assert str(existing) in errors["teacher"][0]


@pytest.mark.parametrize(
    "overrides",
    [
        {"weekdays": TTS},  # disjoint days
        {"start_time": datetime.time(10, 30)},  # starts when the other ends
        {"start_time": datetime.time(7, 30)},  # ends when the other starts
        {"start_date": datetime.date(2027, 1, 1)},  # after the other's course ended
    ],
)
def test_no_clash_on_disjoint_days_times_or_dates(world, overrides):
    make_group(world, end_date=datetime.date(2026, 12, 31))

    candidate(world, room=world["room"], teacher=world["aysulu"], **overrides).full_clean()


def test_open_ended_course_blocks_later_dates(world):
    make_group(world)  # no end date

    group = candidate(world, room=world["room"], start_date=datetime.date(2030, 1, 1))

    assert "room" in errors_of(group)


def test_finished_and_archived_groups_do_not_clash(world):
    finished = make_group(world, status=GroupStatus.FINISHED)
    archived = make_group(world, teacher=world["bekzod"], room=world["uni_room"])
    archived.archive(by=world["admin"])

    candidate(world, room=world["room"], teacher=world["bekzod"]).full_clean()
    assert finished.pk and archived.is_archived


def test_editing_a_group_does_not_clash_with_itself(world):
    group = make_group(world)
    group.start_time = datetime.time(9, 30)

    group.full_clean()


def test_restore_into_a_taken_slot_is_refused_with_a_message(world, client):
    old = make_group(world)
    old.archive(by=world["admin"])
    newer = make_group(world)  # the slot is free while the old group is archived

    with pytest.raises(ValidationError) as caught:
        old.restore(by=world["admin"])
    assert str(newer) in " ".join(caught.value.messages)
    old.refresh_from_db()
    assert old.is_archived

    client.force_login(world["admin"])
    response = client.post(
        reverse("groups:group_restore", args=[old.pk]),
        {"next": old.get_absolute_url()},
        follow=True,
    )
    assert response.status_code == 200
    text = " ".join(str(m) for m in response.context["messages"])
    assert "cannot be restored" in text or "нельзя восстановить" in text
    assert str(newer) in text
    old.refresh_from_db()
    assert old.is_archived


# --- the form ----------------------------------------------------------------


def form_data(world, **overrides):
    data = {
        "direction": world["kids"].pk,
        "level": world["kids56"].pk,
        "teacher": world["aysulu"].pk,
        "room": world["room"].pk,
        "capacity": "",
        "days_pattern": "mwf",
        "start_time": "09:00",
        "duration_minutes": 90,
        "start_date": "2026-09-01",
        "monthly_price": "690 000",
        "status": GroupStatus.RECRUITING,
        "note": "",
    }
    data.update(overrides)
    return data


@pytest.mark.parametrize(
    ("pattern", "days", "mask"),
    [
        ("mwf", [], MWF),
        ("tts", [], TTS),
        ("other", [str(Weekday.SUNDAY)], to_mask([Weekday.SUNDAY])),
        ("mwf", [str(d) for d in (0, 2, 4)], MWF),
    ],
)
def test_form_quick_picks_and_days(world, pattern, days, mask):
    form = GroupForm(data=form_data(world, days_pattern=pattern, weekdays=days))

    assert form.is_valid(), form.errors
    group = form.save()
    assert group.weekdays == mask
    assert group.monthly_price == 690_000
    assert group.capacity == 12


def test_form_refuses_contradicting_days(world):
    form = GroupForm(data=form_data(world, days_pattern="mwf", weekdays=["1"]))

    assert not form.is_valid()
    assert "weekdays" in form.errors


def test_form_other_days_need_a_day(world):
    form = GroupForm(data=form_data(world, days_pattern="other"))

    assert "weekdays" in form.errors


def test_form_reports_clash(world):
    existing = make_group(world)

    form = GroupForm(data=form_data(world, teacher=world["bekzod"].pk))

    assert not form.is_valid()
    assert str(existing) in form.errors["room"][0]


def test_form_offers_only_active_teachers_but_keeps_the_current_one(world):
    group = make_group(world)
    world["aysulu"].is_active = False
    world["aysulu"].save()

    assert world["aysulu"] not in GroupForm().fields["teacher"].queryset
    edit = GroupForm(instance=group)
    assert world["aysulu"] in edit.fields["teacher"].queryset
    assert edit.initial["days_pattern"] == DaysPattern.MWF


# --- scoping (API-030) and restore roles (API-031) --------------------------


@pytest.fixture
def two_teachers_groups(world):
    mine = make_group(world)
    theirs = make_group(world, teacher=world["bekzod"], room=world["room2"])
    return mine, theirs


def test_teacher_sees_only_own_groups_in_list(world, client, two_teachers_groups):
    mine, theirs = two_teachers_groups
    client.force_login(world["aysulu"])

    response = client.get(reverse("groups:group_list"))

    assert [row["object"] for row in response.context["rows"]] == [mine]
    assert response.context["create_url"] is None


def test_teacher_gets_404_on_another_teachers_group(world, client, two_teachers_groups):
    mine, theirs = two_teachers_groups
    comment = Comment(target=theirs, author=world["manager"], text="x")
    comment.save()
    client.force_login(world["aysulu"])

    assert client.get(mine.get_absolute_url()).status_code == 200
    assert client.get(theirs.get_absolute_url()).status_code == 404
    add = reverse("groups:group_comment_add", args=[theirs.pk])
    archive = reverse("groups:group_comment_archive", args=[theirs.pk, comment.pk])
    assert client.post(add, {"comment-text": "hi"}).status_code == 404
    assert (
        client.post(add, {"comment-text": "hi"}, headers={"HX-Request": "true"}).status_code == 404
    )
    assert client.post(archive).status_code == 404
    assert comments_for(theirs).count() == 1


@pytest.mark.parametrize("screen", ["update", "archive", "restore"])
def test_teacher_cannot_write_any_group(world, client, two_teachers_groups, screen):
    """Teachers hold no write / restore role: 403 before any lookup, own group or not.

    That these views also look rows up inside the scope is proven with a
    scoped write role in ``test_ui_framework.test_generic_screens_apply_the_section_scope``.
    """
    mine, theirs = two_teachers_groups
    client.force_login(world["aysulu"])
    method = client.get if screen == "update" else client.post

    for group in (mine, theirs):
        assert method(reverse(f"groups:group_{screen}", args=[group.pk])).status_code == 403


def test_supporter_reads_but_cannot_write_groups(world, client, make_user):
    """Supporters read every group (like managers) but hold no write role."""
    group = make_group(world)
    client.force_login(make_user("sup", Role.SUPPORTER))

    assert client.get(reverse("groups:group_list")).status_code == 200
    assert client.get(group.get_absolute_url()).status_code == 200
    assert client.get(reverse("groups:group_create")).status_code == 403
    assert client.get(reverse("groups:group_update", args=[group.pk])).status_code == 403
    assert client.post(reverse("groups:group_archive", args=[group.pk])).status_code == 403
    group.refresh_from_db()
    assert not group.is_archived


def test_teacher_comments_on_own_group(world, client, two_teachers_groups):
    mine, _ = two_teachers_groups
    client.force_login(world["aysulu"])

    card = client.get(mine.get_absolute_url())
    assert card.context["comment_feed"].add_url
    response = client.post(
        reverse("groups:group_comment_add", args=[mine.pk]), {"comment-text": "Домашка"}
    )

    assert response.status_code == 302
    assert comments_for(mine).get().author == world["aysulu"]


def test_teacher_does_not_see_the_price(world, client, two_teachers_groups):
    mine, _ = two_teachers_groups
    client.force_login(world["aysulu"])

    content = client.get(mine.get_absolute_url()).content.decode()

    assert "690 000" not in content


def test_manager_cannot_restore_a_group(world, client):
    group = make_group(world)
    group.archive(by=world["admin"])
    client.force_login(world["manager"])

    card = client.get(group.get_absolute_url())
    assert card.context["restore_url"] is None
    assert client.post(reverse("groups:group_restore", args=[group.pk])).status_code == 403
    group.refresh_from_db()
    assert group.is_archived


def test_filter_choices_are_scoped(world, client, two_teachers_groups):  # API-032
    client.force_login(world["aysulu"])
    filters = {
        f.param: options
        for f, options, _ in client.get(reverse("groups:group_list")).context["filters"]
    }

    assert [label for _, label in filters["teacher"]] == [str(world["aysulu"])]
    assert "mine" not in filters  # "My groups" is for managers

    client.force_login(world["manager"])
    filters = {
        f.param: options
        for f, options, _ in client.get(reverse("groups:group_list")).context["filters"]
    }
    assert len(filters["teacher"]) == 2
    assert filters["mine"] == [(str(world["manager"].pk), "Только мои")]


# --- list and card -------------------------------------------------------------


def listed(client, **params):
    response = client.get(reverse("groups:group_list"), params)
    assert response.status_code == 200
    return [row["object"] for row in response.context["rows"]]


def test_list_filters_and_search(world, client):
    mine = make_group(world, responsible_manager=world["manager"])
    tts = make_group(
        world,
        teacher=world["bekzod"],
        room=world["uni_room"],
        weekdays=TTS,
        direction=world["ielts"],
        level=world["band5"],
    )
    sunday = make_group(
        world,
        teacher=world["bekzod"],
        room=world["room2"],
        weekdays=to_mask([Weekday.SUNDAY]),
        status=GroupStatus.ACTIVE,
    )
    client.force_login(world["manager"])

    assert set(listed(client)) == {mine, tts, sunday}
    assert listed(client, mine=world["manager"].pk) == [mine]
    assert listed(client, days="tts") == [tts]
    assert listed(client, days="other") == [sunday]
    assert listed(client, branch=world["univer"].pk) == [tts]
    assert listed(client, direction=world["ielts"].pk) == [tts]
    assert listed(client, status=GroupStatus.ACTIVE) == [sunday]
    assert set(listed(client, teacher=world["bekzod"].pk)) == {tts, sunday}
    assert listed(client, q="aysulu") == [mine]
    assert listed(client, q="band") == [tts]
    assert listed(client, q="Aysulu MWF 9:00") == [mine]
    assert listed(client, q="tts") == [tts]


def test_list_row_shows_seats_and_links_to_card(world, client):
    group = make_group(world)
    client.force_login(world["manager"])

    content = client.get(reverse("groups:group_list")).content.decode()

    assert group.get_absolute_url() in content
    assert "0 из 12" in content
    assert 'class="seat-bar ' in content
    assert 'class="badge">' in content
    assert "MWF 09:00–10:30" in content
    assert f">{group.room.name}<" in content or f">{group.room.name}</td>" in content
    assert "Сараев · 101" not in content
    assert "Aysulu Karimova</td>" not in content


def test_group_list_export_outputs_plain_text(world, client):
    from io import BytesIO

    from openpyxl import load_workbook

    group = make_group(world)
    client.force_login(world["admin"])

    response = client.get(reverse("groups:group_export"))

    assert response.status_code == 200
    wb = load_workbook(BytesIO(b"".join(response.streaming_content)))
    rows = list(wb.active.iter_rows(values_only=True))
    assert rows[1] == (
        group.name,
        group.room.name,
        "MWF 09:00–10:30",
        "Aysulu",
        "0/12",
        group.get_status_display(),
    )


def test_group_list_queries_stay_constant(world, client):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    make_group(world)
    client.force_login(world["manager"])
    url = reverse("groups:group_list")

    with CaptureQueriesContext(connection) as one_group:
        assert client.get(url).status_code == 200

    for idx in range(5):
        make_group(
            world,
            room=world["room2"] if idx % 2 else world["uni_room"],
            teacher=world["bekzod"] if idx % 2 else world["aysulu"],
            start_time=datetime.time(11 + idx, 0),
        )

    with CaptureQueriesContext(connection) as many_groups:
        assert client.get(url).status_code == 200

    assert len(many_groups) == len(one_group)


def test_manager_creates_group_from_the_form(world, client):
    client.force_login(world["manager"])

    response = client.post(reverse("groups:group_create"), form_data(world))

    group = Group.objects.get()
    assert response.url == group.get_absolute_url()
    card = client.get(group.get_absolute_url())
    content = card.content.decode()
    assert "690 000 сум" in content
    assert "Ученики группы" in content
    assert card.context["comment_feed"].add_url
    assert card.context["history"]


def test_header_links_to_groups(world, client):
    client.force_login(world["aysulu"])

    content = client.get(reverse("groups:group_list")).content.decode()

    assert ">Группы<" in content


# --- history (API-034) -------------------------------------------------------


def test_history_queries_stay_constant(world, django_assert_max_num_queries):
    group = make_group(world, responsible_manager=world["manager"])
    for hour in range(10, 16):
        group.start_time = datetime.time(hour, 0)
        group.save_as(world["manager"])
    comments = []
    for i in range(15):
        comment = Comment(target=group, author=world["manager"], text=f"c{i}")
        comment.save()
        comments.append(comment)

    # group + comment versions; then one in_bulk each for directions, levels,
    # users and rooms (rooms bring their branch).
    with django_assert_max_num_queries(6):
        entries = history_entries(group, *comments)

    assert len(entries) == 1 + 6 + 15
    assert entries[-1].subject == "Группа · Aysulu · Kids 5-6 · MWF 09:00"
    changed = [e for e in entries if e.subject.startswith("Группа") and not e.is_creation]
    assert changed[0].changes[0].new == "15:00"


def test_history_shows_days_and_price_readably(world):
    group = make_group(world)

    entry = history_entries(group)[0]

    values = {change.label: change.new for change in entry.changes}
    assert values["Дни"] == "MWF"
    assert values["Цена за месяц, сум"] == "690 000 сум"


def test_admin_restore_into_a_taken_slot_reports_instead_of_failing(world, client, make_user):
    from django.contrib.admin import helpers

    old = make_group(world)
    old.archive(by=world["admin"])
    make_group(world)
    client.force_login(make_user("root", Role.ADMIN, is_staff=True, is_superuser=True))

    response = client.post(
        reverse("admin:groups_group_changelist"),
        {"action": "restore_selected", helpers.ACTION_CHECKBOX_NAME: [old.pk]},
        follow=True,
    )

    assert response.status_code == 200
    assert any(m.level_tag == "error" for m in response.context["messages"])
    old.refresh_from_db()
    assert old.is_archived
