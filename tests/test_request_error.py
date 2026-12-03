"""A failed in-place (htmx) action says so (base.html #request-error, feedback.js).

htmx swaps nothing on a 4xx/5xx answer or with the network down, so before this
the old value stayed on screen and looked saved.
"""

import re

import pytest
from django.conf import settings
from django.urls import reverse

from apps.accounts.roles import Role

pytestmark = pytest.mark.django_db


def _region(html):
    match = re.search(r'<div id="request-error"[^>]*>', html)
    assert match, "the error notice is missing"
    return match.group(0)


@pytest.mark.parametrize("role", [Role.MANAGER, Role.TEACHER])
def test_signed_in_pages_carry_the_error_notice(client, make_user, role):
    client.force_login(make_user("someone", role))
    html = client.get(reverse("dashboard:home")).content.decode()
    tag = _region(html)
    assert 'role="alert"' in tag
    assert " hidden" in tag and 'popover="manual"' in tag
    assert "Нет связи с сервером. Ничего не сохранено" in tag
    assert "Не удалось сохранить: сервер ответил ошибкой." in tag
    assert "У вас нет доступа к этому действию." in tag
    assert "Не удалось загрузить данные." in tag
    assert "data-request-error-text" in html and "data-request-error-close" in html


def test_sign_in_page_has_no_error_notice(client):
    html = client.get(reverse("login")).content.decode()
    assert 'id="request-error"' not in html


def test_feedback_script_listens_for_failed_requests():
    script = (settings.BASE_DIR / "static" / "js" / "feedback.js").read_text(encoding="utf-8")
    assert "htmx:responseError" in script and "htmx:sendError" in script
    # Live refreshes fail quietly; the modal handles its own refused answers.
    assert "[data-live-topics]" in script and "modal-body" in script
    assert 'startsWith("realtime")' in script
    assert "[data-request-error-close]" in script


def test_error_notice_has_its_style():
    css = (settings.BASE_DIR / "static" / "src" / "input.css").read_text(encoding="utf-8")
    assert ".request-error {" in css
