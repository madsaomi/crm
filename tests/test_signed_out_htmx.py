"""An htmx request after sign-out: the redirect feedback.js turns into a full page."""

from pathlib import Path

import pytest
from django.conf import settings
from django.urls import reverse

from apps.accounts.roles import Role
from apps.students.models import Student

pytestmark = pytest.mark.django_db


def test_signed_out_htmx_request_is_redirected_to_sign_in(client, make_user):
    # feedback.js relies on this: the followed redirect ends on the login URL.
    student = Student.objects.create(last_name="Иванов", first_name="Иван")
    client.force_login(make_user("mgr", Role.MANAGER))
    client.logout()

    response = client.get(
        reverse("students:student_timeline", args=[student.pk]), headers={"HX-Request": "true"}
    )

    assert response.status_code == 302
    assert response.url.startswith(reverse("login") + "?")


def test_pages_tell_the_script_where_sign_in_is(client, make_user):
    client.force_login(make_user("mgr", Role.MANAGER))

    content = client.get(reverse("students:student_list")).content.decode()

    assert f'data-login-url="{reverse("login")}"' in content


def test_feedback_script_opens_sign_in_instead_of_swapping_it():
    script = (Path(settings.BASE_DIR) / "static" / "js" / "feedback.js").read_text(encoding="utf-8")

    assert "xhr.responseURL" in script
    assert "dataset.loginUrl" in script
    assert "shouldSwap = false" in script
