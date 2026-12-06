"""The home page by role (apps.ui.home): stats and panels registered by the apps."""

import pytest
from django.urls import reverse

from apps.attendance import services as attendance_services
from apps.attendance.home import teacher_home_panel
from apps.attendance.models import AttendanceStatus
from apps.catchups import links
from apps.catchups.home import OVERDUE_DAYS, supporter_home_panel
from apps.ui.home import panels_for, stats_for
from tests import test_catchups as tc

pytestmark = pytest.mark.django_db

world = tc.world


def stat_labels(user):
    return [str(stat.label) for stat in stats_for(user, tc.timezone.localdate())]


def test_teacher_panel_lists_todays_lessons_with_marks_and_own_groups(world):
    lessons = tc.open_september(world)
    day = lessons[0].effective_date
    attendance_services.set_attendance(
        lessons[0], world["enrollment"], status=AttendanceStatus.PRESENT, by=world["teacher"]
    )
    panel = teacher_home_panel(world["teacher"], day)
    assert [row["lesson"].pk for row in panel["rows"]] == [lessons[0].pk]
    assert (panel["rows"][0]["marks"], panel["rows"][0]["students"]) == (1, 1)
    assert panel["rows"][0]["sheet_url"].endswith(f"?month={day:%Y-%m}")
    assert [item["group"].pk for item in panel["own_groups"]] == [world["group"].pk]


def test_another_teacher_sees_none_of_it(world, make_user):
    lessons = tc.open_september(world)
    stranger = make_user("bekzod", tc.Role.TEACHER)
    panel = teacher_home_panel(stranger, lessons[0].effective_date)
    assert panel["rows"] == [] and panel["own_groups"] == []


def test_supporter_panel_puts_own_catchups_first(world):
    day = tc._next_mwf(tc.timezone.localdate())
    theirs = tc.schedule(
        world, date=day, start_time=tc.T(15, 0), supporter=world["other_supporter"]
    )
    mine = tc.schedule(
        world,
        student=world["behind"],
        date=day,
        start_time=tc.T(16, 0),
        room=world["other_room"],
        supporter=world["supporter"],
    )
    panel = supporter_home_panel(world["supporter"], day)
    assert [row["catchup"].pk for row in panel["catchups"]] == [mine.pk, theirs.pk]


def test_supporter_panel_rows_carry_only_done_and_no_show(world):
    day = tc._next_mwf(tc.timezone.localdate())
    catchup = tc.schedule(world, date=day)
    (row,) = supporter_home_panel(world["supporter"], day)["catchups"]
    assert [url for _action, url in row["actions"]] == [
        links.mark_done_url(catchup.pk),
        links.mark_no_show_url(catchup.pk),
    ]
    # A manager only reads catch-ups: no buttons even if the panel were built for them.
    (row,) = supporter_home_panel(world["manager"], day)["catchups"]
    assert row["actions"] == []


def test_supporter_panel_lists_past_unmarked_catchups(world):
    day = tc._next_mwf(tc.timezone.localdate())
    catchup = tc.schedule(world, date=day)
    two_days_later = day + tc.datetime.timedelta(days=2)
    later = supporter_home_panel(world["supporter"], two_days_later)
    assert later["catchups"] == []
    assert [row["catchup"].pk for row in later["overdue"]] == [catchup.pk]
    # Only the last two weeks: older ones are left to the catch-up list.
    too_late = day + tc.datetime.timedelta(days=OVERDUE_DAYS + 1)
    assert supporter_home_panel(world["supporter"], too_late)["overdue"] == []
    tc.services.mark_catchup(catchup, status=tc.CatchUpStatus.DONE, by=world["supporter"])
    assert supporter_home_panel(world["supporter"], two_days_later)["overdue"] == []


def test_home_page_marks_a_past_catchup_done(client, world):
    catchup = tc.schedule(world)
    # Moved into the past directly: the service would refuse a past slot.
    past = tc.timezone.localdate() - tc.datetime.timedelta(days=2)
    tc.CatchUp.objects.filter(pk=catchup.pk).update(date=past)
    catchup.refresh_from_db()
    client.force_login(world["supporter"])
    home = reverse("dashboard:home")
    content = client.get(home, HTTP_ACCEPT_LANGUAGE="ru").content.decode()
    assert f'action="{links.mark_done_url(catchup.pk)}"' in content
    assert f'action="{links.mark_no_show_url(catchup.pk)}"' in content
    assert f'name="next" value="{home}"' in content
    assert past.strftime("%d.%m.%Y") in content

    response = client.post(
        links.mark_done_url(catchup.pk),
        {"record_version": tc.record_version(catchup), "next": home},
        HTTP_HX_REQUEST="true",
    )
    assert response["HX-Redirect"] == home
    catchup.refresh_from_db()
    assert catchup.status == tc.CatchUpStatus.DONE


def test_stats_follow_the_roles(world):
    # «Overdue tasks» (task 18) is for everyone and comes first.
    assert stat_labels(world["teacher"]) == ["Просроченные задачи"]
    assert stat_labels(world["supporter"]) == [
        "Просроченные задачи",
        "Заявки в работе",
        "Пропуски без отработки",
    ]
    assert stat_labels(world["manager"]) == [
        "Просроченные задачи",
        "Долги",
        "Принято за месяц",
        "Прибыль за месяц",
        "Заявки в работе",
        "Пропуски без отработки",
    ]
    assert stat_labels(world["admin"]) == stat_labels(world["manager"])


def test_panels_follow_the_roles(world):
    today = tc.timezone.localdate()

    def templates(user):
        return [panel.template_name for panel in panels_for(user, today)]

    mine = "tasks/home_panel.html"  # «My tasks» (task 18), for everyone, first
    groups = "manager_home/my_groups.html"  # «My groups», managers and administrators
    assert templates(world["teacher"]) == [mine, "attendance/home_panel.html"]
    assert templates(world["supporter"]) == [mine, "catchups/home_panel.html"]
    assert templates(world["manager"]) == [mine, groups]
    assert templates(world["admin"]) == [
        mine,
        "attendance/home_panel.html",
        "catchups/home_panel.html",
        groups,
    ]


def test_debts_stat_sums_the_debts(world):
    from apps.billing import services as billing_services

    tc.open_september(world)
    billing_services.charge_month(world["group"], billing_month=tc.MONTH, by=world["manager"])
    debts = next(s for s in stats_for(world["manager"], tc.MONTH) if str(s.label) == "Долги")
    assert debts.value.alert
    assert debts.value.value.replace("\xa0", " ").endswith("сум")
    assert "1" in debts.value.note


@pytest.mark.parametrize(
    "key,present,absent",
    [
        ("teacher", ["Занятия сегодня", "Мои группы"], ["Долги", "Отработки сегодня"]),
        ("supporter", ["Отработки сегодня", "Пропуски без отработки"], ["Долги"]),
        ("manager", ["Долги", "Мои группы"], ["Занятия сегодня", "Отработки сегодня"]),
    ],
)
def test_home_page_shows_each_role_its_parts(client, world, key, present, absent):
    client.force_login(world[key])
    content = client.get(reverse("dashboard:home"), HTTP_ACCEPT_LANGUAGE="ru").content.decode()
    assert "Здравствуйте" in content
    for text in present:
        assert text in content, text
    for text in absent:
        assert text not in content, text
