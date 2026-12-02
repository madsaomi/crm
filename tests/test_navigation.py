"""The app menu: one sidebar, links grouped, each role sees only what it may open."""

import re

import pytest
from django.urls import reverse

from apps.accounts.roles import Role
from apps.ui.navigation import nav_sections_for

pytestmark = pytest.mark.django_db


def url_names(user) -> list[str]:
    return [link.url_name for section in nav_sections_for(user) for link in section.links]


def current_links(html: str) -> list[str]:
    """Labels of the menu links marked current (sidebar and phone drawer)."""
    pattern = r'aria-current="page">(?:<svg.*?</svg>)?(?:<span class="nav-label">)?([^<]+)<'
    return re.findall(pattern, html, re.S)


def test_admin_sees_every_group_in_order(make_user):
    sections = nav_sections_for(make_user("admin", Role.ADMIN))
    assert [section.group.key for section in sections] == [
        "home",
        "study",
        "people",
        "money",
        "admin",
    ]
    links = [link.url_name for section in sections for link in section.links]
    for url_name in (
        "dashboard:home",
        "groups:group_list",
        "schedule:grid",
        "schedule:booking_list",
        "catchups:queue",
        "catchups:catchup_list",
        "students:student_list",
        "waitlist:application_list",
        "billing:debtor_list",
        "billing:payment_list",
        "catalog:branch_list",
        "staff:list",
        "audit:journal",
        "audit:trash",
    ):
        assert url_name in links


def test_teacher_menu_has_no_money_catchups_waitlist_staff_or_audit(make_user):
    names = url_names(make_user("t", Role.TEACHER))
    for hidden in (
        "billing:debtor_list",
        "billing:payment_list",
        "catchups:queue",
        "waitlist:application_list",
        "staff:list",
        "audit:trash",
    ):
        assert hidden not in names
    assert "groups:group_list" in names and "students:student_list" in names


def test_supporter_has_catchups_but_no_money(make_user):
    names = url_names(make_user("s", Role.SUPPORTER))
    assert "catchups:queue" in names and "catchups:catchup_list" in names
    assert "billing:debtor_list" not in names and "billing:payment_list" not in names


def test_every_menu_link_opens_for_its_role(client, make_user):
    for role in Role:
        user = make_user(f"u-{role}", role)
        client.force_login(user)
        for section in nav_sections_for(user):
            for link in section.links:
                assert client.get(reverse(link.url_name)).status_code == 200, (role, link)


@pytest.mark.parametrize(
    "url_name,expected",
    [
        ("billing:payment_list", "Оплаты"),
        ("billing:debtor_list", "Должники"),
        ("expenses:expense_list", "Расходы"),
        ("expenses:profit_report", "Прибыль"),
        ("schedule:booking_list", "Брони кабинетов"),
        ("catchups:catchup_list", "Отработки"),
        ("audit:trash", "Корзина"),
        ("staff:list", "Сотрудники"),
        ("dashboard:home", "Главная"),
    ],
)
def test_the_open_page_is_marked_once_per_menu(client, make_user, url_name, expected):
    client.force_login(make_user("admin", Role.ADMIN))
    html = client.get(reverse(url_name), HTTP_ACCEPT_LANGUAGE="ru").content.decode()
    marked = [label.strip() for label in current_links(html)]
    # The same menu is in the sidebar and in the phone drawer.
    assert marked == [expected, expected]


def test_reference_data_has_tabs_and_staff_is_not_one(client, make_user):
    client.force_login(make_user("admin", Role.ADMIN))
    rooms = client.get(reverse("catalog:room_list"), HTTP_ACCEPT_LANGUAGE="ru").content.decode()
    # The menu item in the sidebar and the drawer, and the open tab.
    assert [label.strip() for label in current_links(rooms)] == [
        "Справочники",
        "Справочники",
        "Кабинеты",
    ]
    tabs = rooms.split('aria-label="Справочники"', 1)[1].split("</nav>", 1)[0]
    assert reverse("catalog:level_list") in tabs
    assert reverse("staff:list") not in tabs


def test_signed_out_page_has_no_menu(client):
    html = client.get(reverse("login")).content.decode()
    assert "app-sidebar" not in html
    assert reverse("students:student_list") not in html
