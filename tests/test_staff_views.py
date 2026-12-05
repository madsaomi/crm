import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import translation

from apps.accounts.models import User
from apps.accounts.roles import Role
from apps.audit.models import AuditEvent, EventKind
from apps.catalog.models import Branch
from apps.catalog.services import set_staff_branches

pytestmark = pytest.mark.django_db

PASSWORD = "Strong-pass-2026"


@pytest.fixture
def admin(make_user):
    return make_user("boss", Role.ADMIN, first_name="Boss")


@pytest.fixture
def admin_client(client, admin):
    client.force_login(admin)
    return client


@pytest.fixture
def branches():
    return Branch.objects.create(name="Saraev"), Branch.objects.create(name="Univer")


@pytest.fixture
def superuser(django_user_model):
    return django_user_model.objects.create_superuser("root", password="Super-pass-2026")


def test_teacher_cannot_open_staff_screens(client, make_user):
    """Teachers see no phones anywhere, staff phones included (user's decision)."""
    target = make_user("other", Role.MANAGER)
    client.force_login(make_user("teacher", Role.TEACHER))

    assert client.get(reverse("staff:list")).status_code == 403
    rooms = client.get(reverse("catalog:room_list"))
    assert rooms.status_code == 200
    assert reverse("staff:list").encode() not in rooms.content
    assert client.get(reverse("staff:create")).status_code == 403
    assert client.get(reverse("staff:update", args=[target.pk])).status_code == 403
    assert client.get(reverse("staff:password", args=[target.pk])).status_code == 403
    assert client.post(reverse("staff:deactivate", args=[target.pk])).status_code == 403


def test_staff_list_queries_do_not_grow(admin_client, make_user, branches):
    url = reverse("staff:list")

    def count():
        with CaptureQueriesContext(connection) as queries:
            assert admin_client.get(url).status_code == 200
        return len(queries.captured_queries)

    before = count()
    for number in range(5):
        set_staff_branches(make_user(f"person{number}", Role.TEACHER), branches)

    assert count() == before


def test_staff_list_shows_full_name_or_login_and_empty_branches(admin_client, make_user):
    make_user("nameless", Role.SUPPORTER)
    with translation.override("ru"):
        response = admin_client.get(reverse("staff:list"), {"q": "nameless"})
    html = response.content.decode()
    assert "ФИО" in html
    assert '<td class="whitespace-nowrap">nameless</td>' in html
    assert "<td>—</td>" in html


def test_admin_creates_staff_with_both_branches(admin_client, branches):
    response = admin_client.post(
        reverse("staff:create"),
        {
            "username": "aysulu",
            "first_name": "Aysulu",
            "last_name": "K",
            "phone": "+998 90 000 00 00",
            "role": Role.MANAGER,
            "branches": [b.pk for b in branches],
            "password1": PASSWORD,
            "password2": PASSWORD,
        },
    )

    assert response.status_code == 302, response.context["form"].errors
    user = User.objects.get(username="aysulu")
    assert user.role == Role.MANAGER
    assert set(user.branches.all()) == set(branches)
    assert user.check_password(PASSWORD)


def test_create_requires_matching_passwords(admin_client):
    response = admin_client.post(
        reverse("staff:create"),
        {
            "username": "x",
            "first_name": "X",
            "role": Role.TEACHER,
            "password1": PASSWORD,
            "password2": "different-2026",
        },
    )

    assert response.status_code == 200
    assert "password2" in response.context["form"].errors


def test_admin_edits_role_and_branches(admin_client, make_user, branches):
    saraev, univer = branches
    target = make_user("teacher1", Role.TEACHER, first_name="T")
    set_staff_branches(target, [saraev])

    response = admin_client.post(
        reverse("staff:update", args=[target.pk]),
        {
            "username": "teacher1",
            "first_name": "T",
            "role": Role.SUPPORTER,
            "branches": [univer.pk],
        },
    )

    assert response.status_code == 302, response.context["form"].errors
    target.refresh_from_db()
    assert target.role == Role.SUPPORTER
    assert list(target.branches.all()) == [univer]


def test_admin_sets_password(admin_client, make_user):
    target = make_user("teacher1")

    response = admin_client.post(
        reverse("staff:password", args=[target.pk]),
        {"new_password1": PASSWORD, "new_password2": PASSWORD},
    )

    assert response.status_code == 302
    target.refresh_from_db()
    assert target.check_password(PASSWORD)


def test_crm_admin_cannot_take_over_a_superuser(admin_client, superuser):
    """A CRM administrator must not reach /admin/ by re-passwording a superuser."""
    new_password = "New-pass-2026"

    response = admin_client.post(
        reverse("staff:password", args=[superuser.pk]),
        {"new_password1": new_password, "new_password2": new_password},
    )

    assert response.status_code == 404
    superuser.refresh_from_db()
    assert not superuser.check_password(new_password)
    assert admin_client.get(reverse("staff:update", args=[superuser.pk])).status_code == 404
    assert admin_client.post(reverse("staff:deactivate", args=[superuser.pk])).status_code == 404
    superuser.refresh_from_db()
    assert superuser.is_active


def test_superuser_row_hides_actions_from_a_crm_admin(admin_client, superuser):
    content = admin_client.get(reverse("staff:list")).content.decode()

    for name in ("staff:update", "staff:password", "staff:deactivate"):
        assert reverse(name, args=[superuser.pk]) not in content


def test_superuser_still_manages_other_superusers(client, superuser, django_user_model):
    other = django_user_model.objects.create_superuser("root2", password="Other-pass-2026")
    client.force_login(superuser)

    assert client.get(reverse("staff:update", args=[other.pk])).status_code == 200


def test_password_change_is_in_the_audit_journal(admin_client, admin, make_user):
    target = make_user("teacher1")

    response = admin_client.post(
        reverse("staff:password", args=[target.pk]),
        {"new_password1": PASSWORD, "new_password2": PASSWORD},
    )

    assert response.status_code == 302
    event = AuditEvent.objects.get(kind=EventKind.PASSWORD_CHANGED)
    assert event.user == admin
    assert event.target == str(target)
    assert event.details == {"staff_pk": target.pk}


def test_deactivate_and_activate(admin_client, make_user):
    target = make_user("teacher1")

    admin_client.post(reverse("staff:deactivate", args=[target.pk]))
    target.refresh_from_db()
    assert not target.is_active

    admin_client.post(reverse("staff:activate", args=[target.pk]))
    target.refresh_from_db()
    assert target.is_active


def test_deactivated_staff_row_is_muted_with_badge(admin_client, make_user):
    target = make_user("teacher1")
    target.is_active = False
    target.save(update_fields=["is_active"])

    rows = admin_client.get(reverse("staff:list")).context["rows"]
    by_name = {row["object"].username: row for row in rows}

    assert by_name["teacher1"]["muted"] is True
    assert by_name["teacher1"]["badge"]
    assert by_name["boss"]["badge"] is None


def test_password_help_text_is_not_wrapped_in_a_paragraph(admin_client):
    html = admin_client.get(reverse("staff:create")).content.decode()

    assert '<p class="mt-1 text-sm text-muted"' not in html
    assert '_helptext"><ul>' in html


def test_cannot_deactivate_yourself(admin_client, admin):
    response = admin_client.post(reverse("staff:deactivate", args=[admin.pk]), follow=True)

    admin.refresh_from_db()
    assert admin.is_active
    [message] = list(response.context["messages"])
    assert message.level_tag == "error"
    assert str(message) in response.content.decode()


def test_admin_cannot_change_own_role(admin_client, admin):  # OO-013
    response = admin_client.post(
        reverse("staff:update", args=[admin.pk]),
        {"username": "boss", "first_name": "Boss", "role": Role.TEACHER},
    )

    assert response.status_code == 302
    admin.refresh_from_db()
    assert admin.role == Role.ADMIN


def test_admin_can_change_other_roles_but_role_field_is_locked_for_self(admin_client, admin):
    own_form = admin_client.get(reverse("staff:update", args=[admin.pk])).context["form"]

    assert own_form.fields["role"].disabled


def test_branches_shown_in_edit_form_and_kept(admin_client, make_user, branches):
    saraev, _univer = branches
    target = make_user("teacher1", first_name="T")
    set_staff_branches(target, [saraev])

    form = admin_client.get(reverse("staff:update", args=[target.pk])).context["form"]

    assert list(form["branches"].value()) == [saraev.pk]


def test_editing_staff_keeps_archived_branch(admin_client, make_user, branches):  # OO-010
    saraev, _univer = branches
    target = make_user("teacher1", first_name="T")
    set_staff_branches(target, [saraev])
    saraev.archive(by=make_user("someone"))

    response = admin_client.post(
        reverse("staff:update", args=[target.pk]),
        {"username": "teacher1", "first_name": "T", "role": Role.TEACHER, "branches": [saraev.pk]},
    )

    assert response.status_code == 302, response.context["form"].errors
    # user.branches hides archived branches; the assignment itself is kept.
    assert list(Branch.all_objects.filter(staff=target)) == [saraev]


def test_branch_assignment_is_recorded_on_branch_history(client, admin, make_user, branches):
    saraev, _univer = branches
    target = make_user("teacher1", first_name="T")
    client.force_login(admin)

    client.post(
        reverse("staff:update", args=[target.pk]),
        {"username": "teacher1", "first_name": "T", "role": Role.TEACHER, "branches": [saraev.pk]},
    )

    latest = saraev.history.first()
    assert [link.user_id for link in latest.staff.all()] == [target.pk]


def test_reverse_side_branch_writes_are_refused(make_user, branches):
    from apps.catalog.signals import ReverseStaffWriteError

    target = make_user("teacher1")

    with pytest.raises(ReverseStaffWriteError):
        target.branches.set(branches)


def test_set_staff_branches_adds_and_removes(make_user, branches):
    saraev, univer = branches
    target = make_user("teacher1")

    set_staff_branches(target, [saraev])
    set_staff_branches(target, [univer])

    assert list(target.branches.all()) == [univer]
    assert list(saraev.staff.all()) == []


def test_password_view_checks_role_before_lookup(client, make_user):  # CA-014
    client.force_login(make_user("teacher", Role.TEACHER))

    assert client.get(reverse("staff:password", args=[999999])).status_code == 403


def test_deactivate_button_hidden_for_yourself(admin_client, admin):
    content = admin_client.get(reverse("staff:list")).content.decode()

    assert reverse("staff:deactivate", args=[admin.pk]) not in content


def test_staff_list_filters(admin_client, make_user, branches):
    saraev, _ = branches
    manager = make_user("mgr", Role.MANAGER, first_name="Managerka")
    set_staff_branches(manager, [saraev])
    make_user("tch", Role.TEACHER, first_name="Teacherka", is_active=False)

    def names(params):
        return admin_client.get(reverse("staff:list"), params).content.decode()

    assert "Managerka" in names({"role": Role.MANAGER})
    assert "Teacherka" not in names({"role": Role.MANAGER})
    assert "Managerka" in names({"branch": str(saraev.pk)})
    assert "Teacherka" not in names({"branch": str(saraev.pk)})
    assert "Teacherka" in names({"active": "0"})
    assert "Teacherka" not in names({"active": "1"})


def test_staff_changes_are_in_history(client, admin, make_user):
    target = make_user("teacher1")
    client.force_login(admin)

    client.post(reverse("staff:deactivate", args=[target.pk]))

    assert target.history.first().history_user == admin


@pytest.mark.parametrize("role", [Role.MANAGER, Role.SUPPORTER])
def test_other_roles_still_read_staff(client, make_user, role):
    client.force_login(make_user("reader", role))
    assert client.get(reverse("staff:list")).status_code == 200
    rooms = client.get(reverse("catalog:room_list"))
    assert reverse("staff:list").encode() in rooms.content


@pytest.mark.parametrize("role", [Role.MANAGER, Role.SUPPORTER])
def test_other_roles_cannot_change_staff(client, make_user, role):
    target = make_user("target", Role.TEACHER)
    client.force_login(make_user("reader", role))

    assert client.get(reverse("staff:create")).status_code == 403
    assert client.get(reverse("staff:update", args=[target.pk])).status_code == 403
    assert client.get(reverse("staff:password", args=[target.pk])).status_code == 403
    assert client.post(reverse("staff:deactivate", args=[target.pk])).status_code == 403
    target.refresh_from_db()
    assert target.is_active
