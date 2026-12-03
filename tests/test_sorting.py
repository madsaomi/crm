"""Sortable list columns (task 22): a click on a header orders the list."""

import pytest
from django.urls import reverse

from apps.accounts.roles import Role
from apps.catalog.models import Branch, Room
from apps.students.models import Student

pytestmark = pytest.mark.django_db


@pytest.fixture
def rooms():
    branch = Branch.objects.create(name="Сараев")
    return [
        Room.objects.create(branch=branch, name=name, capacity=capacity)
        for name, capacity in (("B-2", 12), ("A-1", 8), ("C-3", 16))
    ]


def names(response):
    return [row["object"].name for row in response.context["rows"]]


def test_header_click_sorts_ascending_then_descending(client, make_user, rooms):
    client.force_login(make_user("admin", Role.ADMIN))
    url = reverse("catalog:room_list")
    capacity = 2  # Name, Branch, Capacity
    assert names(client.get(url, {"sort": capacity})) == ["A-1", "B-2", "C-3"]
    assert names(client.get(url, {"sort": f"-{capacity}"})) == ["C-3", "B-2", "A-1"]
    headers = client.get(url, {"sort": capacity}).context["headers"]
    assert headers[capacity]["direction"] == "ascending"
    assert headers[capacity]["url"].endswith(f"sort=-{capacity}")


def test_bad_sort_values_keep_the_lists_own_order(client, make_user, rooms):
    client.force_login(make_user("admin", Role.ADMIN))
    url = reverse("catalog:room_list")
    default = names(client.get(url))
    for bad in ("99", "abc", "-", "1; drop"):
        assert names(client.get(url, {"sort": bad})) == default


def test_computed_columns_are_not_sortable_and_explicit_ones_are(client, make_user):
    client.force_login(make_user("admin", Role.ADMIN))
    Student.objects.create(last_name="Яковлев", first_name="Ян")
    Student.objects.create(last_name="Абдуллаев", first_name="Азиз")
    response = client.get(reverse("students:student_list"), {"sort": "-1"})
    assert [row["object"].last_name for row in response.context["rows"]] == [
        "Яковлев",
        "Абдуллаев",
    ]
    headers = response.context["headers"]
    assert headers[0]["url"] is None  # «№» is the row number
    assert headers[1]["url"]  # «Full name» sorts by last_name
    assert any(h["url"] is None for h in headers)  # e.g. contacts


def test_sort_links_keep_filters_and_search(client, make_user, rooms):
    client.force_login(make_user("admin", Role.ADMIN))
    response = client.get(reverse("catalog:room_list"), {"q": "1", "page": "1"})
    url = response.context["headers"][0]["url"]
    assert "q=1" in url and "page=" not in url and "sort=0" in url


def test_html_marks_the_sorted_column(client, make_user, rooms):
    client.force_login(make_user("admin", Role.ADMIN))
    html = client.get(reverse("catalog:room_list"), {"sort": "0"}).content.decode()
    assert 'aria-sort="ascending"' in html and "sort-link" in html
