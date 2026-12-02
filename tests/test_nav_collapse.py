"""The left menu folds to icons (task 28): the choice lives in a cookie and the
page is drawn folded from the start."""

import pytest
from django.urls import reverse

from apps.accounts.roles import Role

pytestmark = pytest.mark.django_db


@pytest.fixture
def manager_client(client, make_user):
    client.force_login(make_user("mgr", Role.MANAGER))
    return client


def _html(client):
    return client.get(reverse("dashboard:home")).content.decode()


def test_menu_is_wide_by_default(manager_client):
    html = _html(manager_client)
    assert '<html lang="ru">' in html or 'class="nav-collapsed"' not in html
    assert 'aria-expanded="true"' in html and "Свернуть меню" in html


def test_cookie_draws_the_menu_folded(manager_client):
    manager_client.cookies["nav_collapsed"] = "1"
    html = _html(manager_client)
    assert 'class="nav-collapsed"' in html
    assert 'aria-expanded="false"' in html and 'aria-label="Развернуть меню"' in html


@pytest.mark.parametrize("value", ["0", "yes", ""])
def test_other_cookie_values_keep_it_wide(manager_client, value):
    manager_client.cookies["nav_collapsed"] = value
    assert 'class="nav-collapsed"' not in _html(manager_client)


def test_folded_links_keep_their_names(manager_client):
    manager_client.cookies["nav_collapsed"] = "1"
    html = _html(manager_client)
    # Names stay for screen readers (visually hidden) and as tooltips.
    assert 'title="Ученики"' in html
    assert '<span class="nav-label">Ученики</span>' in html


def test_signed_out_page_has_no_toggle(client):
    html = client.get(reverse("login")).content.decode()
    assert "data-nav-toggle" not in html
