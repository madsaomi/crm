"""The generic screen layer (apps.ui): wiring checks and configurable write roles."""

import pytest
from django import forms
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.db import connection
from django.db.models import Q
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.accounts.roles import Role
from apps.catalog.models import Branch, Direction
from apps.catalog.views import BranchListView
from apps.ui.routing import split_url_prefix
from apps.ui.urls import archivable_urls
from apps.ui.views import (
    ArchivableDetailView,
    ArchivableListView,
    ArchiveView,
    RestoreView,
    ScreenMixin,
    SectionAccessMixin,
    WriteCreateView,
    WriteUpdateView,
)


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


# --- API-021: pluggable views in archivable_urls ----------------------------


class BranchSection(SectionAccessMixin, ScreenMixin):
    """The section class the catalog would share between its branch views."""

    model = Branch
    url_prefix = BranchListView.url_prefix
    read_roles = BranchListView.read_roles
    write_roles = BranchListView.write_roles


class CustomCreate(BranchSection, WriteCreateView):
    pass


class CustomUpdate(BranchSection, WriteUpdateView):
    pass


class CustomArchive(BranchSection, ArchiveView):
    pass


class CustomRestore(BranchSection, RestoreView):
    pass


class CustomDetail(BranchSection, ArchivableDetailView):
    pass


def test_archivable_urls_mounts_passed_views_as_they_are():  # API-021, OO-014
    patterns = archivable_urls(
        "branches",
        list_view=BranchListView,
        form_class=BranchOnlyForm,
        create_view=CustomCreate,
        update_view=CustomUpdate,
        archive_view=CustomArchive,
        restore_view=CustomRestore,
        detail_view=CustomDetail,
    )
    views = {p.name: p.callback for p in patterns}

    assert views["branch_create"].view_class is CustomCreate
    assert views["branch_update"].view_class is CustomUpdate
    assert views["branch_archive"].view_class is CustomArchive
    assert views["branch_restore"].view_class is CustomRestore
    assert views["branch_detail"].view_class is CustomDetail
    # Only the form class is handed over; nothing overrides what the view declares.
    assert views["branch_create"].view_initkwargs == {"form_class": BranchOnlyForm}
    assert views["branch_archive"].view_initkwargs == {}


def test_generic_views_get_the_section_from_the_list_view():  # OO-014
    patterns = archivable_urls("branches", list_view=BranchListView, form_class=BranchOnlyForm)
    initkwargs = {p.name: p.callback.view_initkwargs for p in patterns}

    for name in ("branch_create", "branch_update", "branch_archive", "branch_restore"):
        assert initkwargs[name]["model"] is Branch
        assert initkwargs[name]["url_prefix"] == "catalog:branch"
        assert initkwargs[name]["read_roles"] == BranchListView.read_roles
        assert initkwargs[name]["write_roles"] == BranchListView.write_roles
    assert "branch_detail" not in initkwargs


@pytest.mark.parametrize(
    ("attribute", "value"),
    [
        ("write_roles", (Role.MANAGER,)),
        ("read_roles", (Role.ADMIN,)),
        ("model", Direction),
        ("url_prefix", "catalog:other"),
    ],
)
def test_passed_view_disagreeing_with_the_list_is_rejected(attribute, value):  # OO-014
    mismatched = type("Mismatched", (CustomUpdate,), {attribute: value})

    with pytest.raises(ImproperlyConfigured, match=attribute):
        archivable_urls(
            "branches", list_view=BranchListView, form_class=BranchOnlyForm, update_view=mismatched
        )


def test_section_derives_list_url_from_prefix():  # OO-014
    assert BranchSection().get_list_url_name() == "catalog:branch_list"


def test_archivable_urls_defaults_to_generic_views():  # API-021
    patterns = archivable_urls("branches", list_view=BranchListView, form_class=BranchOnlyForm)
    views = {p.name: p.callback.view_class for p in patterns}

    assert views["branch_create"] is WriteCreateView
    assert views["branch_update"] is WriteUpdateView
    assert views["branch_archive"] is ArchiveView
    assert views["branch_restore"] is RestoreView


@pytest.mark.parametrize(
    ("kwarg", "wrong_view"),
    [
        ("create_view", WriteUpdateView),
        ("update_view", WriteCreateView),
        ("archive_view", RestoreView),
        ("restore_view", ArchiveView),
    ],
)
def test_archivable_urls_rejects_views_that_are_not_subclasses(kwarg, wrong_view):  # API-021
    with pytest.raises(ImproperlyConfigured, match=kwarg):
        archivable_urls(
            "branches", list_view=BranchListView, form_class=BranchOnlyForm, **{kwarg: wrong_view}
        )


# --- configurable read access ------------------------------------------------


class ManagerOnlyBranches(BranchListView):
    read_roles = (Role.MANAGER,)


@pytest.mark.django_db
def test_restricted_read_roles_refuse_other_roles(make_user):
    request = RequestFactory().get("/")
    request.user = make_user("teacher", Role.TEACHER)

    with pytest.raises(PermissionDenied):
        ManagerOnlyBranches.as_view()(request)


@pytest.mark.django_db
def test_restricted_read_roles_admit_listed_roles(make_user):
    request = RequestFactory().get("/")
    request.user = make_user("mgr", Role.MANAGER)

    assert ManagerOnlyBranches.as_view()(request).status_code == 200


def test_read_roles_default_to_every_staff_role():
    from apps.staff.views import StaffListView

    assert set(BranchListView.read_roles) == set(Role)
    assert set(StaffListView.read_roles) == set(Role)


@pytest.mark.django_db
def test_restricted_section_returns_403_to_teacher(client, make_user):
    """Through the URL stack: the students section does not admit teachers."""
    client.force_login(make_user("teacher", Role.TEACHER))

    assert client.get(reverse("students:student_list")).status_code == 403


@pytest.mark.django_db
def test_header_shows_only_sections_the_user_may_read(client, make_user):
    client.force_login(make_user("teacher", Role.TEACHER))
    content = client.get(reverse("catalog:branch_list")).content.decode()

    assert reverse("catalog:branch_list") in content
    assert reverse("students:student_list") not in content

    client.force_login(make_user("mgr", Role.MANAGER))
    content = client.get(reverse("catalog:branch_list")).content.decode()
    assert reverse("students:student_list") in content


def test_archivable_urls_rejects_a_detail_view_of_the_wrong_kind():  # API-021
    with pytest.raises(ImproperlyConfigured, match="detail_view"):
        archivable_urls(
            "branches",
            list_view=BranchListView,
            form_class=BranchOnlyForm,
            detail_view=CustomUpdate,
        )


@pytest.mark.parametrize(
    ("prefix", "ok"),
    [("catalog:branch", True), ("branch", False), (":branch", False), ("a:b:c", False)],
)
def test_split_url_prefix(prefix, ok):  # OO-017
    if ok:
        assert split_url_prefix(prefix) == ("catalog", "branch")
    else:
        with pytest.raises(ImproperlyConfigured, match="namespace:name"):
            split_url_prefix(prefix)


def test_overriding_the_search_condition_makes_a_list_searchable():  # API-027
    class Custom(ArchivableListView):
        def get_search_condition(self, term):
            return Q(name=term)

    assert Custom().is_searchable()
    assert not ArchivableListView().is_searchable()
