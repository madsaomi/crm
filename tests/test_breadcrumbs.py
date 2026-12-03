"""Breadcrumbs above a card and its forms lead back to the list (components/page_header.html)."""

from django.urls import reverse

from apps.accounts.roles import Role
from apps.students.models import Student


def test_card_and_edit_form_show_the_way_back(client, make_user):
    client.force_login(make_user("crumbs", Role.ADMIN))
    pupil = Student.objects.create(last_name="Crumbs", first_name="Test")
    list_url = reverse("students:student_list")

    card = client.get(pupil.get_absolute_url())
    assert card.context["breadcrumbs"][0]["url"] == list_url
    assert 'class="crumbs' in card.content.decode()

    edit = client.get(reverse("students:student_update", args=[pupil.pk]))
    crumbs = edit.context["breadcrumbs"]
    assert [c["url"] for c in crumbs] == [list_url, pupil.get_absolute_url()]

    create = client.get(reverse("students:student_create"))
    assert [c["url"] for c in create.context["breadcrumbs"]] == [list_url]


def test_list_pages_have_no_breadcrumbs(client, make_user):
    client.force_login(make_user("crumbs2", Role.ADMIN))
    page = client.get(reverse("students:student_list"))
    assert 'class="crumbs' not in page.content.decode()


def test_form_errors_are_summarised_and_required_fields_marked(client, make_user):
    client.force_login(make_user("crumbs3", Role.ADMIN))
    url = reverse("students:student_create")
    blank = client.get(url).content.decode()
    assert 'class="field-required"' in blank
    assert "data-form-errors" not in blank
    sent = client.post(url, {}).content.decode()
    assert "data-form-errors" in sent
    assert 'aria-invalid="true"' in sent


def test_sum_fields_format_while_typing_and_forms_warn_before_leaving(client, make_user):
    client.force_login(make_user("crumbs4", Role.ADMIN))
    page = client.get(reverse("expenses:expense_create")).content.decode()
    assert 'name="amount"' in page and "data-sum" in page
    assert "data-warn-unsaved" in page


def test_list_search_announces_the_slash_shortcut(client, make_user):
    client.force_login(make_user("slash", Role.ADMIN))
    page = client.get(reverse("students:student_list")).content.decode()
    assert 'id="list-search"' in page
    assert 'aria-keyshortcuts="/"' in page


def test_pages_say_which_rows_they_show(client, make_user):
    client.force_login(make_user("pages", Role.ADMIN))
    Student.objects.bulk_create(
        [Student(last_name=f"Row{i:02}", first_name="Test") for i in range(30)]
    )
    page = client.get(reverse("students:student_list"), {"page": 2}).content.decode()
    assert "Записи 26–30 из 30" in page


def test_an_empty_search_names_the_term_and_offers_a_reset(client, make_user):
    client.force_login(make_user("empty", Role.ADMIN))
    list_url = reverse("students:student_list")
    page = client.get(list_url, {"q": "Zzyzx"}).content.decode()
    assert "По запросу «Zzyzx» ничего не найдено." in page
    assert f'<a href="{list_url}" class="btn mt-1">Сбросить фильтры</a>' in page


def test_tab_title_names_the_page_then_the_crm(client, make_user):
    client.force_login(make_user("tabs", Role.ADMIN))
    pupil = Student.objects.create(last_name="Tabtitle", first_name="Test")
    card = client.get(pupil.get_absolute_url()).content.decode()
    assert "Tabtitle" in card.split("<title>")[1].split("</title>")[0]
    assert "· CRM учебного центра</title>" in card
    home = client.get("/").content.decode()
    assert "<title>CRM учебного центра</title>" in home


def test_the_first_tab_stop_skips_the_menu(client, make_user):
    client.force_login(make_user("skip", Role.ADMIN))
    page = client.get(reverse("students:student_list")).content.decode()
    body = page.split("<body", 1)[1]
    assert body.index('href="#main"') < body.index("<nav")
    assert "Перейти к содержимому" in body
    assert '<main id="main" tabindex="-1"' in body
