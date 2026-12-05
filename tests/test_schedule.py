"""The schedule grid (apps.schedule): placement maths, what a selection
shows (days, dates, branch), access, and the query budget (SPEC §5.9)."""

import datetime
from html import unescape

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.accounts.roles import Role
from apps.catalog.services import set_staff_branches
from apps.core.money import format_sum
from apps.groups.models import Group, GroupStatus, RoomBooking
from apps.groups.weekdays import MWF, TTS, DaysPattern, Weekday, to_mask
from apps.schedule.grid import (
    DEFAULT_DAY,
    Layout,
    Placement,
    TimeRange,
    build_grid,
    lay_out_lane,
)
from apps.schedule.selection import DayMode, ScheduleSelection
from tests import test_groups
from tests.test_groups import make_group

pytestmark = pytest.mark.django_db

world = test_groups.world  # the shared fixture: branches, rooms, teachers, a manager

GRID = reverse("schedule:grid")
TODAY = timezone.localdate()
MONDAY = TODAY - datetime.timedelta(days=TODAY.weekday())  # this week's Monday
COURSE_START = MONDAY - datetime.timedelta(days=28)


def minutes(hour: int, minute: int = 0) -> int:
    return hour * 60 + minute


def group(world, **overrides) -> Group:
    return make_group(world, **{"start_date": COURSE_START, **overrides})


def shown(response) -> list:
    """Every block of the grid on the page, in grid order."""
    return [
        item for row in response.context["grid"].rows for cell in row.cells for item in cell.items
    ]


def group_of(block) -> Group:
    """The group a block shows (blocks carry display fields only, no group)."""
    groups = Group.all_objects.select_related("teacher")
    by_slot = {(str(g.teacher), g.room_id, g.start_minute): g for g in groups}
    return by_slot[(block.teacher, block.room_id, block.start)]


def shown_groups(response) -> list[Group]:
    return [group_of(block) for block in shown(response) if block.kind == "group"]


def get_grid(client, user, **params):
    # Pin the date to this week's Monday unless a test chooses one: the default
    # day set follows the date's weekday (MWF/TTS), so "today" made these tests
    # pass or fail depending on the day they ran.
    params.setdefault("date", MONDAY.isoformat())
    # One day set unless a test asks otherwise; week mode (both sets) has its own tests.
    params.setdefault("mode", "set")
    client.force_login(user)
    return client.get(GRID, params)


# --- placement maths ------------------------------------------------------------


@pytest.mark.parametrize(("duration", "span"), [(90, 3), (60, 2), (120, 4)])
def test_a_block_spans_its_duration_in_slots(duration, span):
    cells = lay_out_lane(
        [Placement(lane=1, start=minutes(9), end=minutes(9) + duration, item="g")], DEFAULT_DAY
    )
    filled = [cell for cell in cells if not cell.is_empty]
    assert [(cell.first_slot, cell.span) for cell in filled] == [(1, span)]  # 08:30, 09:00
    assert sum(cell.span for cell in cells) == DEFAULT_DAY.slot_count


def test_a_block_off_the_half_hour_covers_every_slot_it_touches():
    cells = lay_out_lane(
        [Placement(lane=1, start=minutes(9, 15), end=minutes(10, 45), item="g")], DEFAULT_DAY
    )
    assert [(c.first_slot, c.span) for c in cells if not c.is_empty] == [(1, 4)]


@pytest.mark.parametrize(("duration", "span"), [(90, 3), (60, 2), (120, 4)])
def test_rooms_as_columns_uses_rowspan(duration, span):
    placements = [Placement(lane="b", start=minutes(10), end=minutes(10) + duration, item="g")]
    grid = build_grid([("a", "A"), ("b", "B")], placements, DEFAULT_DAY, Layout.ROOMS_AS_COLUMNS)

    assert grid.spans_rows
    assert grid.column_headings == ["A", "B"]
    assert [row.heading for row in grid.rows][:3] == ["08:30", "09:00", "09:30"]
    ten = grid.rows[3]
    assert ten.heading == "10:00"
    assert [(c.span, c.items) for c in ten.cells] == [(1, ()), (span, ("g",))]
    assert [c.lane for c in ten.cells] == ["a", "b"]
    # The rows the block covers list only room A's cell: B is covered by the rowspan.
    for row in grid.rows[4 : 3 + span]:
        assert len(row.cells) == 1


@pytest.mark.parametrize(("duration", "span"), [(90, 3), (60, 2), (120, 4)])
def test_times_as_columns_uses_colspan(duration, span):
    placements = [Placement(lane="a", start=minutes(10), end=minutes(10) + duration, item="g")]
    grid = build_grid([("a", "A"), ("b", "B")], placements, DEFAULT_DAY, Layout.TIMES_AS_COLUMNS)

    assert not grid.spans_rows
    assert grid.column_headings[0] == "08:30"
    assert [row.heading for row in grid.rows] == ["A", "B"]
    room_a = grid.rows[0].cells
    assert [c.span for c in room_a if not c.is_empty] == [span]
    assert sum(c.span for c in room_a) == len(grid.column_headings)
    assert all(c.span == 1 and c.is_empty for c in grid.rows[1].cells)


def test_time_range_is_the_working_day_widened_by_the_data():
    assert DEFAULT_DAY == TimeRange(minutes(8, 30), minutes(20, 30))
    assert TimeRange.covering([], default=DEFAULT_DAY) == DEFAULT_DAY
    # A quiet day still shows 08:30–20:30; data outside it widens the range.
    assert TimeRange.covering([(minutes(9), minutes(10))], default=DEFAULT_DAY) == DEFAULT_DAY
    spans = [(minutes(7, 15), minutes(8, 45)), (minutes(18), minutes(22, 10))]
    assert TimeRange.covering(spans, default=DEFAULT_DAY) == TimeRange(minutes(7), minutes(22, 30))


def test_overlapping_blocks_share_one_cell_marked_as_a_conflict():
    placements = [
        Placement(lane=1, start=minutes(9), end=minutes(10, 30), item="group"),
        Placement(lane=1, start=minutes(10), end=minutes(11), item="booking"),
    ]
    [cell] = [c for c in lay_out_lane(placements, DEFAULT_DAY) if not c.is_empty]
    assert cell.items == ("group", "booking")
    assert cell.has_conflict
    assert (cell.first_slot, cell.span) == (1, 4)


def test_blocks_touching_one_slot_are_stacked_without_a_conflict():
    placements = [
        Placement(lane=1, start=minutes(9), end=minutes(9, 45), item="a"),
        Placement(lane=1, start=minutes(9, 45), end=minutes(10, 30), item="b"),
    ]
    [cell] = [c for c in lay_out_lane(placements, DEFAULT_DAY) if not c.is_empty]
    assert cell.items == ("a", "b")
    assert not cell.has_conflict


# --- the selection (GET parameters) ---------------------------------------------


def select(query=None, **kwargs) -> ScheduleSelection:
    options = {"today": MONDAY, "branch_ids": {1, 2}, "default_branch_id": 1, **kwargs}
    return ScheduleSelection.from_query(query or {}, **options)


def test_bad_parameters_fall_back_to_defaults():
    selection = select(
        {"date": "31.02", "branch": "x", "mode": "?", "days": "other", "layout": "z"}
    )
    assert selection == ScheduleSelection(
        branch_id=1,
        date=MONDAY,
        mode=DayMode.WEEK,
        day_set=DaysPattern.MWF,
        layout=Layout.ROOMS_AS_COLUMNS,
    )
    assert select({"branch": "99"}).branch_id == 1  # not a branch on offer


def test_the_set_defaults_to_the_dates_weekday():
    tuesday = MONDAY + datetime.timedelta(days=1)
    assert select({"date": tuesday.isoformat()}).day_set is DaysPattern.TTS
    assert (
        select({"date": (MONDAY + datetime.timedelta(days=6)).isoformat()}).day_set
        is DaysPattern.MWF
    )


def test_arrows_move_a_week_in_set_mode_and_a_day_in_day_mode():
    in_set = select()
    assert f"date={(MONDAY + datetime.timedelta(days=7)).isoformat()}" in in_set.next_query
    assert f"date={(MONDAY - datetime.timedelta(days=7)).isoformat()}" in in_set.previous_query
    in_day = select({"mode": "day"})
    assert f"date={(MONDAY + datetime.timedelta(days=1)).isoformat()}" in in_day.next_query


def test_day_tabs_pick_that_weekday_of_the_same_week():
    wednesday = MONDAY + datetime.timedelta(days=2)
    tabs = select({"date": wednesday.isoformat(), "mode": "day"}).day_tabs
    assert len(tabs) == 7
    assert [tab.is_current for tab in tabs].index(True) == Weekday.WEDNESDAY
    assert f"date={(MONDAY + datetime.timedelta(days=6)).isoformat()}" in tabs[Weekday.SUNDAY].query


def test_only_mine_is_honoured_only_when_offered():
    assert not select({"mine": "1"}).only_mine
    assert select({"mine": "1"}, offers_only_mine=True).only_mine


def test_a_selection_survives_its_own_link():
    selection = select({"mode": "day", "layout": "times", "branch": "2"}, offers_only_mine=True)
    query = dict(pair.split("=") for pair in selection.query()[1:].split("&"))
    again = select(query, offers_only_mine=True)
    assert again == selection


def test_booking_date_is_the_shown_day_of_the_band():
    week = select({"mode": "week"})
    mwf, tts = week.bands()
    assert mwf.booking_date == MONDAY
    assert tts.booking_date == MONDAY + datetime.timedelta(days=1)
    wednesday = MONDAY + datetime.timedelta(days=2)
    assert select({"mode": "day", "date": wednesday.isoformat()}).booking_date == wednesday


# --- set and single-day modes -----------------------------------------------------


def test_set_mode_shows_groups_meeting_on_any_day_of_the_set(world, client):
    mwf = group(world)
    tts = group(world, weekdays=TTS, teacher=world["bekzod"])
    response = get_grid(client, world["manager"], days="mwf")
    assert shown_groups(response) == [mwf]
    response = get_grid(client, world["manager"], days="tts")
    assert shown_groups(response) == [tts]


def test_set_mode_marks_a_group_that_skips_days_of_the_set(world, client):
    partial = group(world, weekdays=to_mask([Weekday.MONDAY, Weekday.WEDNESDAY]))
    full = group(world, room=world["room2"], teacher=world["bekzod"])
    response = get_grid(client, world["manager"], days="mwf")
    notes = {group_of(block): block.days_note for block in shown(response)}
    expected = f"{Weekday.MONDAY.abbreviation}, {Weekday.WEDNESDAY.abbreviation}"
    assert notes == {partial: expected, full: None}
    assert expected in response.content.decode()


def test_sunday_groups_show_in_day_mode_only(world, client):
    sunday = group(world, weekdays=to_mask([Weekday.SUNDAY]))
    sunday_date = MONDAY + datetime.timedelta(days=6)
    assert shown_groups(get_grid(client, world["manager"], days="mwf")) == []
    assert shown_groups(get_grid(client, world["manager"], days="tts")) == []
    response = get_grid(client, world["manager"], mode="day", date=sunday_date.isoformat())
    assert shown_groups(response) == [sunday]


def test_day_mode_shows_exactly_that_weekday(world, client):
    mwf = group(world)
    group(world, weekdays=TTS, teacher=world["bekzod"])
    wednesday = MONDAY + datetime.timedelta(days=2)
    response = get_grid(client, world["manager"], mode="day", date=wednesday.isoformat())
    assert shown_groups(response) == [mwf]
    assert all(block.days_note is None for block in shown(response))


def test_layouts_switch_and_the_choice_is_remembered(world, client):
    group(world)
    response = get_grid(client, world["manager"], layout="times")
    assert response.context["grid"].layout is Layout.TIMES_AS_COLUMNS
    assert 'colspan="3"' in response.content.decode()
    response = client.get(GRID, {"date": MONDAY.isoformat()})
    assert response.context["grid"].layout is Layout.TIMES_AS_COLUMNS
    response = client.get(GRID, {"layout": "rooms", "date": MONDAY.isoformat()})
    assert 'rowspan="3"' in response.content.decode()


def test_rooms_come_in_name_order_with_their_capacity(world, client):
    group(world)
    response = get_grid(client, world["manager"])
    assert response.context["grid"].column_headings == [world["room"], world["room2"]]
    html = response.content.decode()
    assert html.index("101") < html.index("102")


def test_the_grid_shows_the_whole_working_day(world, client):
    group(world)  # 09:00–10:30: the quiet hours around it stay in the grid
    response = get_grid(client, world["manager"])
    hours = [row.heading for row in response.context["grid"].rows]

    assert hours[0] == "08:30"
    assert hours[-1] == "20:00"  # the 20:00–20:30 slot closes the day
    assert len(hours) == 24


# --- the date decides which groups run --------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "visible"),
    [
        ({}, True),
        ({"start_date": MONDAY + datetime.timedelta(days=7)}, False),  # starts later
        ({"end_date": MONDAY - datetime.timedelta(days=1)}, False),  # ended before
        ({"end_date": MONDAY}, True),  # last day is the date
        ({"status": GroupStatus.FINISHED}, False),
    ],
)
def test_the_date_decides_which_groups_run(world, client, overrides, visible):
    made = group(world, **overrides)
    response = get_grid(client, world["manager"], date=MONDAY.isoformat())
    assert (made in shown_groups(response)) is visible


def test_archived_groups_are_not_shown(world, client):
    made = group(world)
    made.archive(by=world["admin"])
    assert shown_groups(get_grid(client, world["manager"])) == []


# --- branch filter ----------------------------------------------------------------


def test_branch_filter(world, client):
    saraev = group(world)
    univer = group(world, room=world["uni_room"], teacher=world["bekzod"])
    assert shown_groups(get_grid(client, world["manager"])) == [saraev]  # first by name
    response = get_grid(client, world["manager"], branch=world["univer"].pk)
    assert shown_groups(response) == [univer]


def test_default_branch_is_the_users_only_branch(world, client):
    univer = group(world, room=world["uni_room"])
    set_staff_branches(world["manager"], [world["univer"]])
    assert shown_groups(get_grid(client, world["manager"])) == [univer]
    set_staff_branches(world["manager"], [world["univer"], world["saraev"]])
    assert shown_groups(get_grid(client, world["manager"])) == []  # two branches: the first


# --- bookings in the grid -----------------------------------------------------------


def booking(world, date, **overrides) -> RoomBooking:
    fields = {
        "room": world["room2"],
        "date": date,
        "start_time": datetime.time(14),
        "end_time": datetime.time(15, 30),
        "reason": "Parents' meeting",
    }
    return RoomBooking.objects.create(**{**fields, **overrides})


def shown_bookings(response) -> list[RoomBooking]:
    blocks = [block for block in shown(response) if block.kind == "booking"]
    by_slot = {(b.room_id, b.start_minute, b.reason): b for b in RoomBooking.all_objects.all()}
    return [by_slot[(block.room_id, block.start, block.reason)] for block in blocks]


def test_bookings_show_on_their_day(world, client):
    wednesday = MONDAY + datetime.timedelta(days=2)
    made = booking(world, wednesday)
    manager = world["manager"]
    assert shown_bookings(get_grid(client, manager, mode="day", date=wednesday.isoformat())) == [
        made
    ]
    assert shown_bookings(get_grid(client, manager, mode="day", date=MONDAY.isoformat())) == []
    # Set mode: the week of the date, the set's days.
    assert shown_bookings(get_grid(client, manager, days="mwf", date=MONDAY.isoformat())) == [made]
    assert shown_bookings(get_grid(client, manager, days="tts", date=MONDAY.isoformat())) == []
    next_week = (MONDAY + datetime.timedelta(days=7)).isoformat()
    assert shown_bookings(get_grid(client, manager, days="mwf", date=next_week)) == []


def test_a_booking_block_is_distinct_and_names_its_reason(world, client):
    booking(world, MONDAY)
    response = get_grid(client, world["manager"], mode="day", date=MONDAY.isoformat())
    [block] = shown(response)
    assert block.kind == "booking"
    assert "Parents&#x27; meeting" in response.content.decode()


def test_an_empty_cell_opens_a_booking_for_its_room_and_half_hour(world, client):
    group(world)  # 09:00–10:30 in room 101, so 08:30 is free
    response = get_grid(client, world["manager"])
    html = unescape(response.content.decode())
    expected = (
        f"{reverse('schedule:booking_create')}?date={MONDAY.isoformat()}"
        f"&room={world['room'].pk}&start=08%3A30&end=09%3A00"
    )

    assert f'data-booking-href="{expected}"' in html


def test_the_empty_cell_shortcut_is_only_for_managers(world, client, make_user):
    group(world)
    response = get_grid(client, make_user("sup_cells", Role.SUPPORTER))

    assert "data-booking-href" not in response.content.decode()


def test_managers_get_pencils_for_groups_and_bookings(world, client):
    made = group(world)
    made_booking = booking(world, MONDAY)
    response = get_grid(client, world["manager"], mode="day", date=MONDAY.isoformat())

    blocks = {block.kind: block for block in shown(response)}
    assert blocks["group"].edit_url == reverse("groups:group_update", args=[made.pk])
    assert blocks["booking"].edit_url == reverse("schedule:booking_update", args=[made_booking.pk])
    html = response.content.decode()
    assert blocks["group"].edit_url in html
    assert blocks["booking"].edit_url in html


def test_teachers_and_supporters_get_no_pencils(world, client, make_user):
    made = group(world)
    made_booking = booking(world, MONDAY)
    group_edit = reverse("groups:group_update", args=[made.pk])
    booking_edit = reverse("schedule:booking_update", args=[made_booking.pk])

    for user in (world["aysulu"], make_user("sup_pencils", Role.SUPPORTER)):
        response = get_grid(client, user, mode="day", date=MONDAY.isoformat())
        assert all(block.edit_url is None for block in shown(response))
        html = response.content.decode()
        assert group_edit not in html
        assert booking_edit not in html


def test_the_booking_form_takes_the_cell_date_room_and_time(world, client):
    client.force_login(world["manager"])

    response = client.get(
        reverse("schedule:booking_create"),
        {
            "date": MONDAY.isoformat(),
            "room": world["room"].pk,
            "start": "08:30",
            "end": "09:00",
        },
    )

    form = response.context["form"]
    assert form.initial["date"] == MONDAY.isoformat()
    assert form.initial["room"] == str(world["room"].pk)
    assert form.initial["start_time"] == "08:30"
    assert form.initial["end_time"] == "09:00"


def test_a_booking_against_a_legacy_group_is_shown_with_a_conflict_mark(world, client):
    legacy = group(world, room=world["room2"], start_time=datetime.time(14))
    clash = RoomBooking(
        room=world["room2"],
        date=MONDAY,
        start_time=datetime.time(15),
        end_time=datetime.time(16),
        reason="Training",
    )
    clash.save()  # past the checks, as legacy data would be
    response = get_grid(client, world["manager"], mode="day", date=MONDAY.isoformat())
    [cell] = [c for row in response.context["grid"].rows for c in row.cells if not c.is_empty]
    assert cell.has_conflict
    assert [group_of(b) for b in cell.items if b.kind == "group"] == [legacy]
    assert len(cell.items) == 2


def test_two_legacy_groups_in_one_room_are_both_shown(world, client):
    group(world)
    other = Group(
        direction=world["kids"],
        level=world["kids56"],
        teacher=world["bekzod"],
        room=world["room"],
        weekdays=MWF,
        start_time=datetime.time(9, 30),
        start_date=COURSE_START,
        capacity=10,
        monthly_price=1,
    )
    other.save()  # no overlap check: legacy data
    response = get_grid(client, world["manager"])
    assert len(shown_groups(response)) == 2
    html = response.content.decode()
    assert "Aysulu" in html and "Bekzod" in html


# --- access ---------------------------------------------------------------------------


def test_every_staff_role_but_unknown_reads_the_grid(world, client, make_user):
    for role in (Role.ADMIN, Role.MANAGER, Role.SUPPORTER, Role.TEACHER):
        assert get_grid(client, make_user(f"u-{role}", role)).status_code == 200
    client.logout()
    assert client.get(GRID).status_code == 302  # to sign-in


def test_teacher_sees_others_groups_without_a_link(world, client):
    own = group(world)
    others = group(world, room=world["room2"], teacher=world["bekzod"])
    response = get_grid(client, world["aysulu"])
    urls = {group_of(block): block.url for block in shown(response)}
    assert urls == {own: own.get_absolute_url(), others: None}
    html = response.content.decode()
    assert own.get_absolute_url() in html
    assert others.get_absolute_url() not in html
    assert "Bekzod" in html


def test_teacher_only_mine_toggle(world, client):
    own = group(world)
    group(world, room=world["room2"], teacher=world["bekzod"])
    response = get_grid(client, world["aysulu"], mine="1")
    assert shown_groups(response) == [own]
    assert response.context["offers_only_mine"]


def test_only_mine_is_not_offered_to_managers(world, client):
    group(world, room=world["room2"], teacher=world["bekzod"])
    response = get_grid(client, world["manager"], mine="1")
    assert len(shown_groups(response)) == 1
    assert not response.context["offers_only_mine"]


def test_supporter_reads_every_group_with_links(world, client, make_user):
    made = group(world)
    response = get_grid(client, make_user("sup", Role.SUPPORTER))
    assert [block.url for block in shown(response)] == [made.get_absolute_url()]
    assert response.context["book_url"] is None


def test_no_price_in_the_grid(world, client):
    group(world, monthly_price=777_777)
    html = get_grid(client, world["admin"]).content.decode()
    assert format_sum(777_777) not in html
    assert "777777" not in html and "777 777" not in html


def test_full_group_shows_no_seats_badge(world, client):
    from apps.groups import services
    from apps.students.models import Student

    made = group(world, capacity=1)
    student = Student.objects.create(first_name="Ivan", last_name="Petrov")
    services.enroll(student, made, contract_number="LS5-1", start_date=TODAY, by=world["manager"])
    response = get_grid(client, world["aysulu"])
    [block] = shown(response)
    assert block.seats == "1/1" and block.is_full
    html = response.content.decode()
    assert "Petrov" not in html and "Ivan" not in html


# --- query budget ---------------------------------------------------------------------


def grid_queries(client, user) -> int:
    with CaptureQueriesContext(connection) as queries:
        response = client.get(GRID)
    assert response.status_code == 200
    return len(queries)


@pytest.mark.parametrize("role_user", ["manager", "aysulu"])
def test_query_count_does_not_grow_with_groups(world, client, role_user):
    client.force_login(world[role_user])
    times = [datetime.time(8 + hour) for hour in range(0, 12, 2)]

    def add_groups(room, teacher, count):
        for index in range(count):
            group(world, room=room, teacher=teacher, start_time=times[index])

    add_groups(world["room"], world["aysulu"], 2)
    booking(
        world, MONDAY, room=world["room"], start_time=datetime.time(19), end_time=datetime.time(20)
    )
    client.get(GRID)  # warm the session
    few = grid_queries(client, world[role_user])
    add_groups(world["room2"], world["bekzod"], 5)
    booking(
        world, MONDAY, room=world["room"], start_time=datetime.time(20), end_time=datetime.time(21)
    )
    many = grid_queries(client, world[role_user])
    assert many == few


# --- review iteration 2 ----------------------------------------------------------------


def test_blocks_carry_display_fields_only(world, client):
    group(world)
    [block] = shown(get_grid(client, world["manager"]))
    assert not hasattr(block, "group")
    assert block.teacher == str(world["aysulu"])
    assert block.level == str(world["kids56"])
    assert block.time_label == "09:00–10:30"
    assert block.seats == "0/12"


def test_no_price_in_a_teachers_grid(world, client):
    group(world, monthly_price=777_777)
    group(world, room=world["room2"], teacher=world["bekzod"], monthly_price=777_777)
    html = get_grid(client, world["aysulu"]).content.decode()
    assert format_sum(777_777) not in html
    assert "777777" not in html and "777 777" not in html


def test_blocks_in_an_archived_room_are_still_shown(world, client):
    made = group(world, room=world["room2"])
    world["room2"].archive(by=world["admin"])
    response = get_grid(client, world["manager"])
    assert shown_groups(response) == [made]
    assert response.context["grid"].column_headings == [world["room"], world["room2"]]
    assert "Archived" in response.content.decode() or "В архиве" in response.content.decode()


def test_an_archived_room_without_blocks_is_left_out(world, client):
    world["room2"].archive(by=world["admin"])
    response = get_grid(client, world["manager"])
    assert response.context["grid"].column_headings == [world["room"]]


def test_the_grid_offers_to_book_a_room(world, client):
    response = get_grid(client, world["manager"])
    assert response.context["book_url"].startswith(reverse("schedule:booking_create"))
    html = response.content.decode()
    assert "Забронировать кабинет" in html


# --- review iteration 3: filter bar and empty day ------------------------------------------


def test_the_filter_bar_is_a_search_form_with_reset_when_filtered(world, client):
    group(world)
    client.force_login(world["manager"])
    html = client.get(GRID).content.decode()  # no parameters at all: nothing to reset
    assert 'role="search"' in html
    assert f'href="{GRID}" class="btn"' not in html
    html = get_grid(client, world["manager"], days="tts").content.decode()
    assert f'href="{GRID}" class="btn"' in html


def test_an_empty_day_shows_the_empty_state_instead_of_a_table(world, client):
    response = get_grid(client, world["manager"])
    html = response.content.decode()
    assert 'id="schedule-grid"' not in html
    assert "В этот день занятий и броней нет." in html


def test_grid_without_any_branch_says_to_add_one(client, make_user):
    client.force_login(make_user("mgr_nobranch", Role.MANAGER))

    content = client.get(GRID).content.decode()

    assert "Филиалов пока нет" in content
    assert "В этом филиале пока нет кабинетов" not in content


# --- week mode: MWF above TTS, as on the centre's sheet ----------------------------------


def week_grid(client, user, **params):
    params.setdefault("date", MONDAY.isoformat())
    client.force_login(user)
    return client.get(GRID, params)


def band_groups(response) -> list[list[Group]]:
    return [
        [
            group_of(item)
            for row in band["grid"].rows
            for cell in row.cells
            for item in cell.items
            if item.kind == "group"
        ]
        for band in response.context["bands"]
    ]


def test_week_is_the_default_and_stacks_mwf_above_tts(world, client):
    mwf = group(world)
    tts = group(world, weekdays=TTS, teacher=world["bekzod"], room=world["room2"])
    response = week_grid(client, world["manager"])
    assert response.context["selection"].mode is DayMode.WEEK
    assert [band["label"] for band in response.context["bands"]] == ["MWF", "TTS"]
    assert band_groups(response) == [[mwf], [tts]]
    html = response.content.decode()
    assert html.index('class="schedule-band-label">MWF') < html.index(
        'class="schedule-band-label">TTS'
    )


def test_week_bands_share_columns(world, client):
    group(world, start_time=datetime.time(9))
    group(
        world,
        weekdays=TTS,
        teacher=world["bekzod"],
        room=world["room2"],
        start_time=datetime.time(18),
    )
    response = week_grid(client, world["manager"], layout="times")
    mwf, tts = response.context["bands"]
    assert mwf["grid"].column_headings == tts["grid"].column_headings
    assert [room.pk for room in mwf["rooms"]] == [room.pk for room in tts["rooms"]]


def test_rooms_sort_naturally():
    from apps.catalog.models import Room
    from apps.schedule.timetable import room_sort_key

    rooms = [Room(pk=index, name=name) for index, name in enumerate(["10", "2", "1", "Зал"])]
    assert [room.name for room in sorted(rooms, key=room_sort_key)] == ["1", "2", "10", "Зал"]


def test_week_legend_lists_directions_once(world, client):
    group(world)
    group(world, weekdays=TTS, teacher=world["bekzod"], room=world["room2"])
    legend = week_grid(client, world["manager"]).context["legend"]
    assert [name for _tint, name in legend] == [str(world["kids56"].direction)]


def test_week_mode_hides_money_from_teachers(world, client):
    group(world, monthly_price=777_777)
    group(world, weekdays=TTS, teacher=world["bekzod"], room=world["room2"], monthly_price=777_777)
    html = week_grid(client, world["aysulu"]).content.decode()
    assert format_sum(777_777) not in html
