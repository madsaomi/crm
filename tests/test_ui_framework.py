"""The generic screen layer (apps.ui): wiring checks and configurable write roles."""

import pytest
from django import forms
from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.accounts.roles import Role
from apps.catalog.models import Branch, Direction
from apps.catalog.views import BranchListView
from apps.ui.urls import archivable_urls
from apps.ui.views import ArchivableListView, ScreenMixin


class BranchOnlyForm(forms.ModelForm):
    class Meta:
        model = Branch
        fields = ["name"]


class DirectionOnlyForm(forms.ModelForm):
    class Meta:
        model = Direction
        fields = ["name"]


def test_archivable_urls_rejects_mismatched_form():  # API-014
    with pytest.raises(ImproperlyConfigured, match="DirectionOnlyForm"):
        archivable_urls("branches", list_view=BranchListView, form_class=DirectionOnlyForm)


def test_archivable_urls_rejects_bad_prefix():  # API-014
    class NoNamespace(ArchivableListView):
        model = Branch
        url_prefix = "branch"

    with pytest.raises(ImproperlyConfigured, match="namespace:name"):
        archivable_urls("branches", list_view=NoNamespace, form_class=BranchOnlyForm)


def test_archivable_urls_rejects_non_archivable_model():  # API-014
    from apps.accounts.models import User

    class Users(ArchivableListView):
        model = User
        url_prefix = "x:user"

    class UserForm(forms.ModelForm):
        class Meta:
            model = User
            fields = ["username"]

    with pytest.raises(ImproperlyConfigured, match="ArchivableModel"):
        archivable_urls("users", list_view=Users, form_class=UserForm)


def test_archivable_urls_derives_names_and_model():
    patterns = archivable_urls("branches", list_view=BranchListView, form_class=BranchOnlyForm)

    assert [p.name for p in patterns] == [
        "branch_list",
        "branch_create",
        "branch_update",
        "branch_archive",
        "branch_restore",
    ]


def test_screen_without_list_url_is_misconfigured():  # API-016
    with pytest.raises(ImproperlyConfigured, match="list_url_name"):
        ScreenMixin().get_list_url_name()


@pytest.mark.django_db
def test_write_roles_drive_list_buttons(make_user):  # CA-012
    class ManagerEditableBranches(BranchListView):
        write_roles = (Role.MANAGER,)

    Branch.objects.create(name="Saraev")
    request = RequestFactory().get("/")
    request.user = make_user("mgr", Role.MANAGER)

    response = ManagerEditableBranches.as_view()(request)

    assert response.context_data["create_url"] is not None
    assert response.context_data["has_actions"]


@pytest.mark.django_db
def test_default_write_roles_hide_buttons_from_managers(make_user):
    Branch.objects.create(name="Saraev")
    request = RequestFactory().get("/")
    request.user = make_user("mgr", Role.MANAGER)

    response = BranchListView.as_view()(request)

    assert response.context_data["create_url"] is None
    assert not response.context_data["has_actions"]


@pytest.mark.django_db
def test_filter_options_are_queried_once(admin_client_factory):
    """API-017: the options query runs once although both queryset and template use it."""
    client = admin_client_factory()
    branch = Branch.objects.create(name="Saraev")
    url = reverse("catalog:room_list")

    with CaptureQueriesContext(connection) as queries:
        client.get(url, {"branch": str(branch.pk)})

    option_queries = [q for q in queries.captured_queries if 'FROM "catalog_branch"' in q["sql"]]
    assert len(option_queries) == 1
