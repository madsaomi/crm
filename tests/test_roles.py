import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.http import HttpResponse
from django.test import RequestFactory
from django.views import View

from apps.accounts.access import RoleRequiredMixin, role_required
from apps.accounts.roles import Role, can_act_as, is_admin, user_role

pytestmark = pytest.mark.django_db


def test_new_users_default_to_least_privileged_role(django_user_model):
    user = django_user_model.objects.create_user(username="new", password="x")
    assert user.role == Role.TEACHER


def test_superuser_gets_admin_role(django_user_model):
    user = django_user_model.objects.create_superuser(username="root", password="x")
    assert user.role == Role.ADMIN


@pytest.mark.parametrize(
    ("role", "allowed", "expected"),
    [
        (Role.MANAGER, (Role.MANAGER,), True),
        (Role.TEACHER, (Role.MANAGER,), False),
        (Role.SUPPORTER, (Role.MANAGER, Role.SUPPORTER), True),
        (Role.ADMIN, (Role.TEACHER,), True),  # admins pass every gate
    ],
)
def test_can_act_as(make_user, role, allowed, expected):
    assert can_act_as(make_user(role=role), *allowed) is expected


def test_superuser_with_teacher_role_acts_as_admin(make_user):  # CA-002
    user = make_user(role=Role.TEACHER, is_superuser=True)

    assert can_act_as(user, Role.ADMIN)
    assert is_admin(user)
    assert user_role(user) == Role.TEACHER  # exact role is still reported


def test_exact_role_helpers(make_user):  # API-004
    assert user_role(make_user(role=Role.SUPPORTER)) == Role.SUPPORTER
    assert user_role(AnonymousUser()) is None
    assert is_admin(make_user("a", Role.ADMIN))
    assert not is_admin(make_user("m", Role.MANAGER))


def test_anonymous_user_cannot_act_in_any_role():
    assert can_act_as(AnonymousUser(), Role.TEACHER) is False
    assert is_admin(AnonymousUser()) is False


def _view(request):
    return HttpResponse("ok")


def test_role_required_allows_matching_role(make_user):
    request = RequestFactory().get("/")
    request.user = make_user(role=Role.MANAGER)

    assert role_required(Role.MANAGER)(_view)(request).status_code == 200


def test_role_required_forbids_other_roles(make_user):
    request = RequestFactory().get("/")
    request.user = make_user(role=Role.TEACHER)

    with pytest.raises(PermissionDenied):
        role_required(Role.MANAGER)(_view)(request)


def test_role_required_redirects_anonymous_to_login():
    request = RequestFactory().get("/secret/")
    request.user = AnonymousUser()

    response = role_required(Role.MANAGER)(_view)(request)

    assert response.status_code == 302
    assert "/accounts/login/" in response.url


class ManagersOnly(RoleRequiredMixin, View):
    allowed_roles = (Role.MANAGER,)

    def get(self, request):
        return HttpResponse("ok")


def test_mixin_allows_matching_role(make_user):  # API-008
    request = RequestFactory().get("/")
    request.user = make_user(role=Role.MANAGER)

    assert ManagersOnly.as_view()(request).status_code == 200


def test_mixin_forbids_other_roles(make_user):
    request = RequestFactory().get("/")
    request.user = make_user(role=Role.TEACHER)

    with pytest.raises(PermissionDenied):
        ManagersOnly.as_view()(request)


def test_mixin_redirects_anonymous_to_login():
    request = RequestFactory().get("/secret/")
    request.user = AnonymousUser()

    response = ManagersOnly.as_view()(request)

    assert response.status_code == 302
    assert "/accounts/login/" in response.url


def test_mixin_without_roles_is_misconfigured(make_user):
    class Unconfigured(RoleRequiredMixin, View):
        pass

    request = RequestFactory().get("/")
    request.user = make_user()

    with pytest.raises(ImproperlyConfigured):
        Unconfigured.as_view()(request)
