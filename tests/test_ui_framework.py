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


@pytest.mark.django_db
def test_short_form_without_fieldsets_keeps_single_column(client, make_user):
    client.force_login(make_user("admin", Role.ADMIN))
    response = client.get(reverse("catalog:branch_create"))
    assert response.status_code == 200
    body = response.content.decode()
    assert 'class="card card-padded max-w-xl"' in body
    assert "form-section-grid" not in body
    assert '<label class="field-label" for="id_name">' in body
    assert 'name="name"' in body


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
    views = {p.name: p.callback.view_class for p in patterns}

    for name in ("branch_create", "branch_update", "branch_archive", "branch_restore"):
        assert views[name].model is Branch
        assert views[name].url_prefix == "catalog:branch"
        assert views[name].read_roles == BranchListView.read_roles
        assert views[name].write_roles == BranchListView.write_roles
        assert views[name].restore_roles == BranchListView.restore_roles
        assert views[name].section_key == BranchListView.section_key
    assert "branch_detail" not in views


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

    assert issubclass(views["branch_create"], WriteCreateView)
    assert issubclass(views["branch_update"], WriteUpdateView)
    assert issubclass(views["branch_archive"], ArchiveView)
    assert issubclass(views["branch_restore"], RestoreView)


# --- API-030: row scoping ----------------------------------------------------


class SaraevOnlySection(SectionAccessMixin, ScreenMixin):
    """Managers may write and restore, but reach only the branch named "Saraev"."""

    model = Branch
    url_prefix = "catalog:branch"
    read_roles = (Role.ADMIN, Role.MANAGER)
    write_roles = (Role.ADMIN, Role.MANAGER)
    restore_roles = (Role.ADMIN, Role.MANAGER)

    @classmethod
    def scope_queryset(cls, queryset, user):
        return queryset.filter(name="Saraev")


class SaraevOnlyList(SaraevOnlySection, ArchivableListView):
    pass


def _scoped_views(**passed):
    patterns = archivable_urls(
        "branches",
        list_view=SaraevOnlyList,
        section=SaraevOnlySection,
        form_class=BranchOnlyForm,
        detail_view=passed.pop("detail_view", CustomScopedDetail),
        **passed,
    )
    return {p.name.removeprefix("branch_"): p.callback for p in patterns}


class CustomScopedDetail(SaraevOnlySection, ArchivableDetailView):
    pass


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("screen", "method"),
    [
        ("detail", "get"),
        ("update", "get"),
        ("update", "post"),
        ("archive", "post"),
        ("restore", "post"),
    ],
)
def test_generic_screens_apply_the_section_scope(make_user, screen, method):  # API-030
    inside = Branch.objects.create(name="Saraev")
    outside = Branch.objects.create(name="Univer")
    admin = make_user("boss", Role.ADMIN)
    if screen == "restore":
        inside.archive(by=admin)
        outside.archive(by=admin)
    view = _scoped_views()[screen]
    factory = RequestFactory()

    def call(branch):
        request = getattr(factory, method)("/", {"name": branch.name} if method == "post" else {})
        request.user = make_user(f"mgr-{branch.pk}-{screen}", Role.MANAGER)
        request._messages = _NoMessages()
        return view(request, pk=branch.pk)

    from django.http import Http404

    with pytest.raises(Http404):
        call(outside)
    assert call(inside).status_code in (200, 302)


class _NoMessages:
    def add(self, *args, **kwargs):
        pass


@pytest.mark.django_db
def test_list_applies_the_section_scope(make_user):  # API-030
    Branch.objects.create(name="Saraev")
    Branch.objects.create(name="Univer")
    request = RequestFactory().get("/")
    request.user = make_user("mgr", Role.MANAGER)

    response = SaraevOnlyList.as_view()(request)

    assert [row["object"].name for row in response.context_data["rows"]] == ["Saraev"]


def test_scoped_list_without_section_is_refused():  # API-030: fail closed
    with pytest.raises(ImproperlyConfigured, match="scope_queryset"):
        archivable_urls("branches", list_view=SaraevOnlyList, form_class=BranchOnlyForm)


def test_list_must_inherit_the_section():  # API-030
    with pytest.raises(ImproperlyConfigured, match="inherit the section"):
        archivable_urls(
            "branches",
            list_view=BranchListView,
            section=SaraevOnlySection,
            form_class=BranchOnlyForm,
        )


def test_passed_view_must_inherit_the_section():  # API-030
    with pytest.raises(ImproperlyConfigured, match="update_view"):
        _scoped_views(update_view=CustomUpdate)


def test_generic_defaults_carry_section_methods():  # API-030
    views = _scoped_views()

    for screen in ("create", "update", "archive", "restore"):
        assert issubclass(views[screen].view_class, SaraevOnlySection)


# --- API-031: restore roles --------------------------------------------------


def test_restore_roles_default_to_administrators():
    assert SectionAccessMixin.restore_roles == (Role.ADMIN,)
    assert RestoreView().allowed_roles == (Role.ADMIN,)


@pytest.mark.django_db
def test_restore_action_follows_restore_roles(make_user):  # API-031
    class ManagerWritableBranches(BranchListView):
        write_roles = (Role.ADMIN, Role.MANAGER)

    Branch.objects.create(name="Saraev").archive(by=make_user("boss", Role.ADMIN))
    request = RequestFactory().get("/", {"archived": "1"})
    request.user = make_user("mgr", Role.MANAGER)

    rows = ManagerWritableBranches.as_view()(request).context_data["rows"]

    assert [str(action.label) for action, _ in rows[0]["actions"]] == []


# --- API-032 / API-033: filters and row actions ------------------------------


@pytest.mark.django_db
def test_filter_choices_receive_the_user(make_user):  # API-032
    from apps.ui.listing import ListFilter

    seen = []

    class PersonalBranches(BranchListView):
        filters = (
            ListFilter(
                param="mine",
                label="Mine",
                lookup="name",
                choices=lambda user: seen.append(user) or [("Saraev", user.username)],
            ),
            ListFilter(param="none", label="None", lookup="name", choices=lambda user: []),
        )

    request = RequestFactory().get("/")
    request.user = make_user("mgr", Role.MANAGER)

    response = PersonalBranches.as_view()(request)

    assert seen == [request.user]
    shown = [f.param for f, _, _ in response.context_data["filters"]]
    assert shown == ["mine"]  # a filter without options is hidden


def test_filter_lookup_may_be_a_condition():  # API-032
    from apps.ui.listing import ListFilter

    list_filter = ListFilter(
        param="p", label="P", lookup=lambda value: Q(name__startswith=value), choices=lambda u: []
    )
    queryset = Branch.objects.all()

    filtered = list_filter.apply(queryset, "Sa", [("Sa", "Sa")])

    assert "LIKE" in str(filtered.query).upper()


def test_row_action_url_for_child_routes():  # API-033
    from apps.ui.listing import RowAction

    action = RowAction(label="Open", url_for=lambda obj: f"/parent/{obj.pk}/child/")

    assert action.url(Branch(pk=7)) == "/parent/7/child/"
    with pytest.raises(ImproperlyConfigured):
        RowAction(label="Neither")
    with pytest.raises(ImproperlyConfigured):
        RowAction(label="Both", url_name="x", url_for=lambda obj: "/")


def test_row_actions_component_posts_next():  # API-033
    from django.template.loader import render_to_string

    from apps.ui.listing import RowAction

    action = RowAction(label="Archive", url_for=lambda obj: "/c/1/archive/", method="post")
    html = render_to_string(
        "components/row_actions.html",
        {"actions": [(action, "/c/1/archive/")], "next": "/parent/1/"},
    )

    assert 'name="next" value="/parent/1/"' in html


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
    # Staff narrow the default: teachers see no staff phones (user's decision).
    assert set(StaffListView.read_roles) == set(Role) - {Role.TEACHER}


@pytest.mark.django_db
def test_restricted_section_returns_403_to_teacher(client, make_user):
    """Through the URL stack: only managers and administrators add students."""
    client.force_login(make_user("teacher", Role.TEACHER))

    assert client.get(reverse("students:student_create")).status_code == 403


@pytest.mark.django_db
def test_header_shows_only_sections_the_user_may_read(client, make_user, monkeypatch):
    from apps.ui import navigation

    managers_only = navigation.HeaderLink(
        key="managers-only",
        label="Managers only",
        url_name="staff:list",
        roles=(Role.MANAGER,),
    )
    monkeypatch.setitem(navigation._registry, managers_only.key, managers_only)
    teacher = make_user("teacher", Role.TEACHER)

    assert managers_only not in navigation.header_links_for(teacher)
    assert managers_only in navigation.header_links_for(make_user("mgr", Role.MANAGER))

    client.force_login(teacher)
    content = client.get(reverse("catalog:branch_list")).content.decode()
    assert reverse("catalog:branch_list") in content
    # Teachers read their own groups' students (SPEC §4), so the link is there.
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
