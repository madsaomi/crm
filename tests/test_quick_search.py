"""The quick search (Ctrl+K): what each role finds, and nothing more than its screens show."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.students.models import Student
from apps.ui.search import search_all
from tests import test_catchups as tc

pytestmark = pytest.mark.django_db

world = tc.world


def found(user, term):
    """{group label: [hit titles]} for ``term``."""
    return {str(g.label): [h.title for h in g.hits] for g in search_all(user, term)}


def test_name_finds_the_student_for_every_reader(world):
    for key in ("admin", "manager", "supporter", "teacher"):
        assert found(world[key], "Иванов Тим")["Ученики"] == ["Иванов Тимур"], key


def test_phone_search_only_for_who_sees_contacts(world):
    assert found(world["manager"], "90 123 45")["Ученики"] == ["Иванов Тимур"]
    assert "Ученики" not in found(world["teacher"], "90 123 45")


def test_teacher_finds_only_own_students_and_groups(world, make_user):
    stranger = make_user("bekzod", tc.Role.TEACHER)
    assert found(stranger, "Иванов") == {}
    assert found(stranger, "MWF") == {}
    assert found(world["teacher"], "MWF")["Группы"] == [str(world["group"])]


def test_groups_by_days_time_and_teacher(world):
    title = str(world["group"])
    for term in ("mwf", "9:00", "09", "Aysulu", "IELTS Pre", "101 MWF"):
        assert found(world["manager"], term).get("Группы") == [title], term
    assert "Группы" not in found(world["manager"], "TTS")
    assert "Группы" not in found(world["manager"], "14:00")


def test_contract_numbers_not_for_teachers(world):
    assert found(world["supporter"], "LS5-101")["Номера договоров"] == ["LS5-101 · Иванов Тимур"]
    assert "Номера договоров" not in found(world["teacher"], "LS5-101")
    assert "Номера договоров" not in found(world["manager"], "Иванов")  # needs a digit


def test_applications_not_for_teachers(world):
    from apps.waitlist.models import Application

    Application.objects.create(student=world["student"], direction=world["group"].direction)
    assert found(world["manager"], "Иванов")["Заявки"]
    assert "Заявки" not in found(world["teacher"], "Иванов")


def test_endpoint_lists_menu_sections_and_hints(client, world):
    client.force_login(world["manager"])
    url = reverse("quick_search")
    sections = client.get(url, {"q": "долж"}, HTTP_ACCEPT_LANGUAGE="ru").content.decode()
    assert 'href="/debtors/"' in sections and 'role="option"' in sections
    assert "хотя бы два" in client.get(url, {"q": "д"}, HTTP_ACCEPT_LANGUAGE="ru").content.decode()
    nothing = client.get(url, {"q": "zzzz"}, HTTP_ACCEPT_LANGUAGE="ru").content.decode()
    assert "ничего не найдено" in nothing
    client.force_login(world["teacher"])
    assert 'href="/debtors/"' not in client.get(url, {"q": "долж"}).content.decode()


def test_endpoint_needs_sign_in(client):
    response = client.get(reverse("quick_search"), {"q": "Иванов"})
    assert response.status_code == 302 and "/accounts/login/" in response["Location"]


def test_queries_do_not_grow_with_matches(world):
    def count():
        with CaptureQueriesContext(connection) as ctx:
            search_all(world["admin"], "Иванов")
        return len(ctx.captured_queries)

    before = count()
    for i in range(8):
        Student.objects.create(last_name="Иванов", first_name=f"Ученик{i}")
    assert count() == before


def test_search_dialog_is_on_every_signed_in_page(client, world):
    client.force_login(world["teacher"])
    html = client.get(reverse("dashboard:home"), HTTP_ACCEPT_LANGUAGE="ru").content.decode()
    assert reverse("quick_search") in html and 'role="dialog"' in html and "Ctrl K" in html
