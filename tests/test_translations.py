"""The Russian translation catalog stays intact.

A previous run wrote ``locale/ru/LC_MESSAGES/django.po`` through Windows
PowerShell with the wrong encoding and every new ``msgstr`` became question
marks. These tests are the guard rail: no ``msgstr`` may be only ``?``, and the
queue screen actually renders its Russian title.
"""

from __future__ import annotations

import re

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import translation

from apps.accounts.roles import Role

pytestmark = pytest.mark.django_db


def _po_entries() -> list[str]:
    path = settings.LOCALE_PATHS[0] / "ru" / "LC_MESSAGES" / "django.po"
    text = path.read_text(encoding="utf-8")
    return re.split(r"\n\n", text)


def test_no_msgstr_is_only_question_marks():
    """No ``msgstr`` consists only of ``?`` (Cyrillic lost to a bad encoding)."""
    for entry in _po_entries():
        for msgstr in re.findall(r'^msgstr "(.*)"$', entry, flags=re.M):
            # Strip format specifiers and whitespace: what is left must not be
            # a run of question marks.
            remainder = re.sub(r"%((\(\w+\))?[sd])", "", msgstr)
            remainder = re.sub(r"\s", "", remainder)
            assert not remainder or not all(ch == "?" for ch in remainder), (
                f"msgstr is only question marks: {msgstr!r}"
            )


def test_no_entry_is_fuzzy():
    """A fuzzy entry is ignored and its English text is shown instead."""
    fuzzy = [entry for entry in _po_entries() if "#, fuzzy" in entry]
    assert not fuzzy, [re.search(r'^msgid "(.*)"', entry, re.M).group(1) for entry in fuzzy]


def test_queue_screen_renders_russian_title(client, make_user):
    """The absence queue, under ``ru``, shows «Очередь пропусков»."""
    client.force_login(make_user("sup", Role.SUPPORTER))
    with translation.override("ru"):
        response = client.get(reverse("catchups:queue"))
    assert response.status_code == 200
    assert "Очередь пропусков" in response.content.decode()


@pytest.mark.parametrize(
    ("url_name", "title"),
    [
        ("groups:group_create", "Новая группа"),
        ("students:student_create", "Новый ученик"),
        ("schedule:booking_create", "Новая бронь кабинета"),
    ],
)
def test_sectioned_create_forms_use_russian_model_titles(client, make_user, url_name, title):
    client.force_login(make_user("admin", Role.ADMIN))
    with translation.override("ru"):
        response = client.get(reverse(url_name))
        assert response.context["page_title"] == title
    assert response.status_code == 200
    body = response.content.decode()
    assert 'class="card card-padded max-w-3xl"' in body
    assert 'class="form-section-grid"' in body
