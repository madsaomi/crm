"""One-off room bookings (RoomBooking, apps.groups / apps.schedule): screens,
access, and the overlap rules with groups both ways, under the room lock
(SPEC §5.9)."""

import datetime
from urllib.parse import quote

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from apps.accounts.roles import Role
from apps.catalog.models import Room
from apps.groups import services
from apps.groups.models import Group, GroupStatus, RoomBooking
from apps.groups.weekdays import TTS
from apps.schedule.links import booking_url
from tests import test_groups
from tests.test_enrollments import locked_models  # noqa: F401  (fixture)
from tests.test_groups import form_data, make_group

pytestmark = pytest.mark.django_db

world = test_groups.world  # the shared fixture: branches, rooms, teachers, a manager

TODAY = timezone.localdate()
# A Monday at least a day ahead, so bookings on it are "future" for groups.
NEXT_MONDAY = TODAY + datetime.timedelta(days=7 - TODAY.weekday())
COURSE_START = TODAY - datetime.timedelta(days=30)


def at(hour: int, minute: int = 0) -> datetime.time:
    return datetime.time(hour, minute)


def new_booking(world, **overrides) -> RoomBooking:
    fields = {
        "room": world["room"],
        "date": NEXT_MONDAY,
        "start_time": at(14),
        "end_time": at(15, 30),
        "reason": "Parents' meeting",
    }
    return RoomBooking(**{**fields, **overrides})


def book(world, by=None, **overrides) -> RoomBooking:
    return services.save_booking(new_booking(world, **overrides), by=by or world["manager"])


def group(world, **overrides) -> Group:
    return make_group(world, **{"start_date": COURSE_START, **overrides})


def booking_form(world, **overrides) -> dict:
    data = {
        "room": world["room"].pk,
        "date": NEXT_MONDAY.isoformat(),
        "start_time": "14:00",
        "end_time": "15:30",
        "reason": "Parents' meeting",
    }
    return {**data, **overrides}


# --- the model's own rules -----------------------------------------------------------


def test_end_must_come_after_start(world):
    booking = new_booking(world, start_time=at(15), end_time=at(15))
    with pytest.raises(ValidationError) as caught:
        booking.full_clean()
    assert "end_time" in caught.value.message_dict


def test_reason_is_required(world):
    with pytest.raises(ValidationError) as caught:
        new_booking(world, reason="   ").full_clean()
    assert "reason" in caught.value.message_dict


# --- booking against groups and bookings -----------------------------------------------


def test_booking_refused_over_a_running_groups_lesson(world):
    group(world, start_time=at(14, 30))  # MWF, a Monday lesson at 14:30–16:00
    with pytest.raises(ValidationError) as caught:
        book(world)
    assert "room" in caught.value.message_dict
    assert not RoomBooking.objects.exists()


@pytest.mark.parametrize(
    "group_overrides",
    [
        {"weekdays": TTS},  # no lesson on Monday
        {"start_time": at(15, 30)},  # right after the booking
        {"room": "room2"},  # another room
        {"status": GroupStatus.FINISHED},
        {"end_date": NEXT_MONDAY - datetime.timedelta(days=1)},  # course over by then
    ],
)
def test_booking_allowed_when_no_lesson_takes_the_room(world, group_overrides):
    if "room" in group_overrides:
        group_overrides = {"room": world[group_overrides["room"]]}
    group(world, **{"start_time": at(14), **group_overrides})
    assert book(world).pk is not None


def test_booking_allowed_before_the_course_starts(world):
    group(world, start_date=NEXT_MONDAY + datetime.timedelta(days=7), start_time=at(14))
    assert book(world).pk is not None


def test_booking_refused_over_another_booking(world):
    book(world)
    with pytest.raises(ValidationError) as caught:
        book(world, start_time=at(15), end_time=at(16))
    assert "room" in caught.value.message_dict


def test_adjacent_and_other_room_bookings_are_fine(world):
    book(world)
    assert book(world, start_time=at(15, 30), end_time=at(16)).pk
    assert book(world, room=world["room2"]).pk


def test_editing_a_booking_does_not_clash_with_itself(world):
    booking = book(world)
    booking.end_time = at(16)
    services.save_booking(booking, by=world["manager"])
    booking.refresh_from_db()
    assert booking.end_time == at(16)


# --- groups against future bookings ---------------------------------------------------------


def candidate_group(world, **overrides) -> Group:
    fields = {
        "direction": world["kids"],
        "level": world["kids56"],
        "teacher": world["aysulu"],
        "room": world["room"],
        "weekdays": 0b1,  # Monday
        "start_time": at(15),
        "duration_minutes": 90,
        "start_date": COURSE_START,
        "capacity": 10,
        "monthly_price": 1,
    }
    return Group(**{**fields, **overrides})


def test_save_group_refuses_a_future_booking_in_its_room(world):
    book(world)
    clash = candidate_group(world)
    with pytest.raises(ValidationError) as caught:
        services.save_group(clash, by=world["manager"])
    assert "room" in caught.value.message_dict
    assert clash.pk is None


def test_save_group_ignores_past_bookings(world):
    last_monday = NEXT_MONDAY - datetime.timedelta(days=7)
    if last_monday >= TODAY:  # pragma: no cover - NEXT_MONDAY is always ahead
        last_monday -= datetime.timedelta(days=7)
    RoomBooking.objects.create(
        room=world["room"], date=last_monday, start_time=at(15), end_time=at(16), reason="Old"
    )
    assert services.save_group(candidate_group(world), by=world["manager"]).pk


def test_save_group_ignores_bookings_on_other_days_or_after_the_course(world):
    book(world)
    assert services.save_group(candidate_group(world, weekdays=0b10), by=world["manager"]).pk
    ended = candidate_group(
        world, end_date=NEXT_MONDAY - datetime.timedelta(days=1), room=world["room"]
    )
    ended.teacher = world["bekzod"]
    assert services.save_group(ended, by=world["manager"]).pk


def test_group_form_shows_the_booking_clash_on_the_room(world, client):
    book(world)
    client.force_login(world["manager"])
    data = form_data(
        world,
        start_date=COURSE_START.isoformat(),
        days_pattern="other",
        weekdays=["0"],
        start_time="15:00",
    )
    response = client.post(reverse("groups:group_create"), data)
    assert response.status_code == 200
    assert response.context["form"].errors["room"]


def test_restore_group_refuses_a_booking_made_while_archived(world):
    archived = group(world, weekdays=0b1, start_time=at(15))
    archived.archive(by=world["admin"])
    book(world)
    with pytest.raises(ValidationError):
        services.restore_group(archived, by=world["admin"])
    archived.refresh_from_db()
    assert archived.is_archived


def test_archived_bookings_do_not_block(world):
    booking = book(world)
    services.archive_booking(booking, by=world["manager"])
    assert services.save_group(candidate_group(world), by=world["manager"]).pk
    with pytest.raises(ValidationError):
        services.restore_booking(booking, by=world["admin"])
    booking.refresh_from_db()
    assert booking.is_archived


# --- locks ------------------------------------------------------------------------------------


def test_booking_services_lock_the_room(world, locked_models):  # noqa: F811
    booking = book(world)
    assert locked_models == [Room]
    assert booking.created_by == world["manager"]

    locked_models.clear()
    booking.reason = "Training"
    services.save_booking(booking, by=world["admin"])
    assert locked_models == [RoomBooking, Room]  # booking → room, the documented order

    locked_models.clear()
    services.archive_booking(booking, by=world["admin"])
    services.restore_booking(booking, by=world["admin"])
    assert locked_models == [RoomBooking, RoomBooking, Room]


def test_editing_keeps_who_booked_and_refuses_archived(world):
    booking = book(world)
    booking.reason = "Training"
    services.save_booking(booking, by=world["admin"])
    booking.refresh_from_db()
    assert booking.created_by == world["manager"]
    services.archive_booking(booking, by=world["admin"])
    stale = RoomBooking.all_objects.get(pk=booking.pk)
    stale.archived_at = None
    with pytest.raises(ValidationError):
        services.save_booking(stale, by=world["admin"])


def test_group_save_still_locks_the_room_first(world, locked_models):  # noqa: F811
    services.save_group(candidate_group(world), by=world["manager"])
    assert locked_models[:2] == [Room, type(world["aysulu"])]


# --- screens and access -------------------------------------------------------------------


def test_manager_books_a_room_through_the_form(world, client):
    client.force_login(world["manager"])
    response = client.post(reverse("schedule:booking_create"), booking_form(world))
    booking = RoomBooking.objects.get()
    assert response.status_code == 302
    assert response["Location"] == booking_url(booking)
    assert booking.created_by == world["manager"]
    assert booking.history.get().history_user == world["manager"]


def test_form_shows_the_overlap_next_to_the_room(world, client):
    group(world, start_time=at(14))
    client.force_login(world["manager"])
    response = client.post(reverse("schedule:booking_create"), booking_form(world))
    assert response.status_code == 200
    assert response.context["form"].errors["room"]


def test_form_refuses_end_before_start(world, client):
    client.force_login(world["manager"])
    response = client.post(
        reverse("schedule:booking_create"), booking_form(world, end_time="13:00")
    )
    assert "end_time" in response.context["form"].errors


def test_create_prefills_the_date_from_the_grid(world, client):
    client.force_login(world["manager"])
    response = client.get(reverse("schedule:booking_create"), {"date": NEXT_MONDAY.isoformat()})
    assert response.context["form"].initial["date"] == NEXT_MONDAY.isoformat()


@pytest.mark.parametrize("role", [Role.TEACHER, Role.SUPPORTER])
def test_teachers_and_supporters_cannot_book(world, client, make_user, role):
    client.force_login(make_user("reader", role))
    assert client.get(reverse("schedule:booking_create")).status_code == 403
    assert client.post(reverse("schedule:booking_create"), booking_form(world)).status_code == 403
    assert not RoomBooking.objects.exists()


@pytest.mark.parametrize("role", [Role.TEACHER, Role.SUPPORTER, Role.MANAGER])
def test_every_grid_reader_reads_bookings(world, client, make_user, role):
    booking = book(world)
    client.force_login(make_user("reader", role))
    listing = client.get(reverse("schedule:booking_list"))
    assert listing.status_code == 200
    assert booking.reason.replace("'", "&#x27;") in listing.content.decode()
    assert client.get(booking_url(booking)).status_code == 200


def test_teacher_sees_no_write_buttons_on_bookings(world, client):
    booking = book(world)
    client.force_login(world["aysulu"])
    response = client.get(booking_url(booking))
    assert response.context["edit_url"] is None
    assert response.context["archive_url"] is None
    assert client.get(reverse("schedule:booking_list")).context["create_url"] is None


def test_list_filters_by_branch_and_period(world, client):
    upcoming = book(world)
    past = RoomBooking.objects.create(
        room=world["uni_room"],
        date=TODAY - datetime.timedelta(days=3),
        start_time=at(10),
        end_time=at(11),
        reason="Old",
    )
    client.force_login(world["manager"])
    url = reverse("schedule:booking_list")

    def listed(**params):
        return [row["object"] for row in client.get(url, params).context["rows"]]

    assert listed(period="upcoming") == [upcoming]
    assert listed(period="past") == [past]
    assert listed(branch=world["univer"].pk, period="") == [past]
    # The bare URL lists from today on; «All» (``period=``) lists every date.
    assert listed() == [upcoming]
    assert listed(period="") == [past, upcoming]


def test_booking_list_keeps_date_in_one_line(world, client):
    booking = book(world)
    client.force_login(world["manager"])

    html = client.get(reverse("schedule:booking_list")).content.decode()
    detail_url = reverse("schedule:booking_detail", args=[booking.pk])
    assert (
        f'<td class="whitespace-nowrap"><a href="{detail_url}" class="link">'
        f"{booking.date:%d.%m.%Y}</a></td>" in html
    )


def test_archive_and_restore_through_the_screens(world, client):
    booking = book(world)
    client.force_login(world["manager"])
    client.post(reverse("schedule:booking_archive", args=[booking.pk]))
    booking.refresh_from_db()
    assert booking.is_archived
    # Restoring is for administrators (SPEC §6.1).
    assert client.post(reverse("schedule:booking_restore", args=[booking.pk])).status_code == 403
    client.force_login(world["admin"])
    client.post(reverse("schedule:booking_restore", args=[booking.pk]))
    booking.refresh_from_db()
    assert not booking.is_archived


def test_restore_into_a_taken_slot_shows_a_message(world, client):
    booking = book(world)
    services.archive_booking(booking, by=world["admin"])
    book(world)
    client.force_login(world["admin"])
    response = client.post(reverse("schedule:booking_restore", args=[booking.pk]), follow=True)
    assert response.status_code == 200
    assert [m.level_tag for m in response.context["messages"]] == ["error"]


def test_booking_history_is_on_its_card(world, client):
    booking = book(world)
    booking.reason = "Training"
    services.save_booking(booking, by=world["admin"])
    client.force_login(world["manager"])
    history = client.get(booking_url(booking)).context["history"]
    assert len(history) == 2


def test_header_link_for_grid_readers(world, client, make_user):
    client.force_login(world["aysulu"])
    html = client.get(reverse("schedule:grid")).content.decode()
    assert reverse("schedule:grid") in html
    assert reverse("schedule:booking_list") in html


# --- review iteration 2: past bookings block nothing ---------------------------------------


LAST_MONDAY = NEXT_MONDAY - datetime.timedelta(days=14)  # always before today


def past_booking(world, **overrides) -> RoomBooking:
    booking = new_booking(world, date=LAST_MONDAY, **overrides)
    booking.save()  # created back then, when the room was free
    return booking


def test_editing_a_past_booking_a_later_group_overlaps_is_allowed(world):
    booking = past_booking(world)
    group(world, start_date=LAST_MONDAY - datetime.timedelta(days=7), start_time=at(14))
    booking.reason = "Parents' meeting, moved"
    services.save_booking(booking, by=world["manager"])
    booking.refresh_from_db()
    assert booking.reason == "Parents' meeting, moved"


def test_a_past_booking_neither_blocks_nor_is_blocked(world):
    past_booking(world)
    later = group(world, start_date=LAST_MONDAY - datetime.timedelta(days=7), start_time=at(14))
    assert later.pk  # the group was not refused for the past booking
    booking = RoomBooking.objects.get()
    booking.reason = "Still the meeting"
    services.save_booking(booking, by=world["manager"])  # nor is it checked against the group


def test_the_date_window_is_owned_by_occupancy_with_today_passed_in(world):
    from apps.groups import occupancy

    booking = past_booking(world)
    group(world, start_date=LAST_MONDAY - datetime.timedelta(days=7), start_time=at(14))
    assert occupancy.groups_clashing_with_booking(booking, today=TODAY) == []
    assert len(occupancy.groups_clashing_with_booking(booking, today=LAST_MONDAY)) == 1
    assert occupancy.is_history(booking, today=TODAY)
    assert not occupancy.is_history(booking, today=LAST_MONDAY)


def test_both_models_name_their_conflicts_alike(world):
    booking = book(world)
    clash = candidate_group(world, start_time=at(14))
    assert clash.booking_conflicts(today=TODAY) == [booking]
    assert clash.group_conflicts() == []
    other = new_booking(world, start_time=at(15))
    assert other.booking_conflicts(today=TODAY) == [booking]
    assert other.group_conflicts(today=TODAY) == []


def test_the_bookings_list_offers_to_book_a_room(world, client):
    client.force_login(world["manager"])
    response = client.get(reverse("schedule:booking_list"))
    assert "Забронировать кабинет" in response.content.decode()


# --- review iteration 3: no booking for a past date ----------------------------------------


def test_a_new_booking_for_a_past_date_is_refused_on_date(world):
    with pytest.raises(ValidationError) as caught:
        book(world, date=LAST_MONDAY)
    assert list(caught.value.message_dict) == ["date"]
    assert not RoomBooking.objects.exists()


@pytest.mark.parametrize(
    "change",
    [
        {"date": LAST_MONDAY - datetime.timedelta(days=1)},
        {"start_time": at(9)},
        {"end_time": at(17)},
        {"room": "room2"},
    ],
)
def test_moving_a_past_booking_is_refused(world, change):
    booking = past_booking(world)
    for name, value in change.items():
        setattr(booking, name, world[value] if name == "room" else value)
    with pytest.raises(ValidationError) as caught:
        services.save_booking(booking, by=world["manager"])
    assert "date" in caught.value.message_dict


def test_moving_a_future_booking_into_the_past_is_refused(world):
    booking = book(world)
    booking.date = LAST_MONDAY
    with pytest.raises(ValidationError) as caught:
        services.save_booking(booking, by=world["manager"])
    assert "date" in caught.value.message_dict


def test_booking_today_is_allowed(world):
    assert book(world, date=TODAY, start_time=at(22), end_time=at(23)).pk


def test_the_form_shows_the_past_date_next_to_the_date(world, client):
    client.force_login(world["manager"])
    response = client.post(
        reverse("schedule:booking_create"), booking_form(world, date=LAST_MONDAY.isoformat())
    )
    assert response.status_code == 200
    assert response.context["form"].errors["date"]


# --- the bookings list opens on «From today on» ----------------------------------------------


def test_the_bookings_list_opens_on_from_today_on(world, client):
    book(world)
    client.force_login(world["manager"])
    response = client.get(reverse("schedule:booking_list"))
    html = response.content.decode()
    assert '<option value="upcoming" selected>' in html
    # The default is not a filter the user set: no «Reset».
    assert response.context["is_filtered"] is False


def test_the_empty_default_list_says_no_upcoming_bookings(world, client):
    past_booking(world)
    client.force_login(world["manager"])
    url = reverse("schedule:booking_list")
    assert "Предстоящих броней кабинетов нет." in client.get(url).content.decode()
    every_date = client.get(url, {"period": ""}).content.decode()
    assert "Предстоящих броней кабинетов нет." not in every_date


def test_a_saved_all_dates_view_keeps_its_empty_period(world, client):
    client.force_login(world["manager"])
    url = reverse("schedule:booking_list")
    every_date = client.get(url, {"period": ""}).context["saved_views"]
    assert every_date["action_url"] == f"{url}?period="
    assert client.get(url).context["saved_views"]["action_url"] == url


# --- booking a free slot of the grid -------------------------------------------------------


def day_grid(client, user, date, **params):
    client.force_login(user)
    query = {"mode": "day", "date": date.isoformat(), **params}
    return client.get(reverse("schedule:grid"), query)


def test_a_free_slot_of_a_future_day_books_that_room_and_time(world, client):
    book(world)  # room 101, 14:00-15:30: room 102 is free beside it
    response = day_grid(client, world["manager"], NEXT_MONDAY, branch=world["saraev"].pk)
    html = response.content.decode()
    assert "schedule-free" in html
    assert f"room={world['room2'].pk}&amp;start_time=14:00" in html
    assert "&amp;next=" in html


@pytest.mark.parametrize("mode", ["week", "set"])
def test_no_free_slot_links_when_a_slot_is_several_dates(world, client, mode):
    book(world)
    branch = world["saraev"].pk
    response = day_grid(client, world["manager"], NEXT_MONDAY, branch=branch, mode=mode)
    assert response.context["has_blocks"]
    assert "schedule-free" not in response.content.decode()


def test_no_free_slot_links_on_a_past_day(world, client):
    past_booking(world)
    response = day_grid(client, world["manager"], LAST_MONDAY, branch=world["saraev"].pk)
    assert response.context["has_blocks"]
    assert "schedule-free" not in response.content.decode()


def test_teachers_get_no_free_slot_links(world, client):
    book(world)
    response = day_grid(client, world["aysulu"], NEXT_MONDAY, branch=world["saraev"].pk)
    assert response.context["has_blocks"]
    assert "schedule-free" not in response.content.decode()


def test_create_prefills_room_and_an_hour_from_a_free_slot(world, client):
    client.force_login(world["manager"])
    query = {"date": NEXT_MONDAY.isoformat(), "room": world["room2"].pk, "start_time": "14:00"}
    initial = client.get(reverse("schedule:booking_create"), query).context["form"].initial
    assert initial["room"] == world["room2"].pk
    assert initial["start_time"] == "14:00"
    assert initial["end_time"] == "15:00"


def test_create_ignores_a_bad_room_or_time(world, client):
    world["room2"].archive(by=world["admin"])
    client.force_login(world["manager"])
    url = reverse("schedule:booking_create")
    for query in ({"room": "x", "start_time": "25:99"}, {"room": world["room2"].pk}):
        initial = client.get(url, query).context["form"].initial
        assert not initial.get("room")
        assert not initial.get("start_time")
        assert not initial.get("end_time")


def test_a_late_slot_gets_no_end_past_midnight(world, client):
    client.force_login(world["manager"])
    response = client.get(reverse("schedule:booking_create"), {"start_time": "23:30"})
    initial = response.context["form"].initial
    assert initial["start_time"] == "23:30"
    assert not initial.get("end_time")


def test_booking_from_the_grid_goes_back_to_the_grid(world, client):
    client.force_login(world["manager"])
    grid = f"{reverse('schedule:grid')}?mode=day&date={NEXT_MONDAY.isoformat()}"
    url = f"{reverse('schedule:booking_create')}?next={quote(grid)}"
    response = client.post(url, booking_form(world))
    assert response.status_code == 302
    assert response["Location"] == grid
    assert client.get(url).context["cancel_url"] == grid


def test_an_outside_next_falls_back_to_the_booking_card(world, client):
    client.force_login(world["manager"])
    url = f"{reverse('schedule:booking_create')}?next={quote('https://example.com/')}"
    response = client.post(url, booking_form(world))
    assert response["Location"] == booking_url(RoomBooking.objects.get())
