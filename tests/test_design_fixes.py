"""Small design fixes from the DESIGN.md audit: texts and buttons each role should see."""

from django.urls import reverse

from apps.accounts.roles import Role


def _search_texts(client, user):
    client.force_login(user)
    page = client.get(reverse("students:student_list")).content.decode()
    hint = client.get(reverse("quick_search")).content.decode()
    return page, hint


def test_quick_search_names_only_what_the_role_can_find(client, make_user):
    page, hint = _search_texts(client, make_user("srch-admin", Role.ADMIN))
    assert "номер договора" in page and "номер договора" in hint

    page, hint = _search_texts(client, make_user("srch-sup", Role.SUPPORTER))
    assert "телефон" in page and "телефон" in hint
    assert "договор" not in page and "договор" not in hint

    page, hint = _search_texts(client, make_user("srch-teach", Role.TEACHER))
    assert "телефон" not in hint and "договор" not in hint
    assert 'placeholder="Ученик, группа…"' in page


def test_attendance_report_offers_reset_only_when_filtered(client, make_user):
    client.force_login(make_user("rep-admin", Role.ADMIN))
    url = reverse("attendance:report")
    assert ">Сбросить</a>" not in client.get(url).content.decode()


def test_no_inline_handlers_in_the_page_frame(client, make_user):
    client.force_login(make_user("inline", Role.ADMIN))
    page = client.get(reverse("students:student_list")).content.decode()
    assert "onchange=" not in page
    assert 'name="language" data-autosubmit' in page


def test_profit_report_offers_reset_only_for_another_year(client, make_user):
    client.force_login(make_user("profit-admin", Role.ADMIN))
    url = reverse("expenses:profit_report")
    assert ">Сбросить</a>" not in client.get(url).content.decode()
    other = client.get(url, {"year": "2025"}).content.decode()
    assert f'<a href="{url}" class="btn">Сбросить</a>' in other
