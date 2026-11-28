import pytest
from django.conf import settings
from django.urls import reverse

pytestmark = pytest.mark.django_db


def test_home_redirects_anonymous_to_login(client):
    response = client.get(reverse("dashboard:home"))

    assert response.status_code == 302
    assert response.url.startswith(reverse("login"))


def test_home_renders_for_signed_in_user(client, make_user):
    client.force_login(make_user("aysulu"))

    response = client.get(reverse("dashboard:home"))

    assert response.status_code == 200
    assert b"aysulu" in response.content


def test_login_page_renders(client):
    assert client.get(reverse("login")).status_code == 200


def test_language_switch_sets_cookie_and_redirects(client):
    response = client.post(reverse("set_language"), {"language": "en", "next": "/"})

    assert response.status_code == 302
    assert response.cookies[settings.LANGUAGE_COOKIE_NAME].value == "en"


def test_default_language_is_russian(client):
    response = client.get(reverse("login"))

    assert response.headers["Content-Language"] == "ru"
