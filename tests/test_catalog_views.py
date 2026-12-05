import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.accounts.roles import Role
from apps.catalog.models import Branch, Direction, Level, Room, Textbook
from apps.core.versions import record_version

pytestmark = pytest.mark.django_db

LIST_URLS = [
    "catalog:branch_list",
    "catalog:room_list",
    "catalog:direction_list",
    "catalog:level_list",
    "catalog:textbook_list",
]


@pytest.fixture
def admin_client(client, make_user):
    client.force_login(make_user("boss", Role.ADMIN))
    return client


@pytest.fixture
def teacher_client(client, make_user):
    client.force_login(make_user("teacher", Role.TEACHER))
    return client


@pytest.fixture
def branch():
    return Branch.objects.create(name="Saraev", address="Main st. 1")


# --- access ----------------------------------------------------------------


@pytest.mark.parametrize("url_name", LIST_URLS)
def test_anonymous_is_sent_to_login(client, url_name):
    response = client.get(reverse(url_name))

    assert response.status_code == 302
    assert response.url.startswith(reverse("login"))


@pytest.mark.parametrize("url_name", LIST_URLS)
def test_every_role_can_read_lists(client, make_user, url_name):
    for role in Role:
        client.force_login(make_user(f"user-{role}", role))
        assert client.get(reverse(url_name)).status_code == 200


def test_branch_list_queries_do_not_grow(admin_client, branch):
    url = reverse("catalog:branch_list")

    def count():
        with CaptureQueriesContext(connection) as queries:
            assert admin_client.get(url).status_code == 200
        return len(queries.captured_queries)

    before = count()
    for number in range(5):
        Branch.objects.create(name=f"Branch {number}")

    assert count() == before


@pytest.mark.parametrize(
    ("screen", "model", "numeric_value"),
    [
        ("room", Room, 24),
        ("level", Level, 7),
        ("direction", Direction, None),
        ("branch", Branch, None),
        ("textbook", Textbook, None),
    ],
)
def test_reference_list_keeps_names_together_and_aligns_numbers(
    admin_client, branch, screen, model, numeric_value
):
    fields = {}
    if model is Room:
        fields = {"branch": branch, "capacity": numeric_value}
    if model is Level:
        fields = {"direction": Direction.objects.create(name="English"), "order": numeric_value}
    model.objects.create(name="Design test record", **fields)

    html = admin_client.get(reverse(f"catalog:{screen}_list")).content.decode()
    assert '<td class="whitespace-nowrap">Design test record</td>' in html
    if numeric_value is not None:
        assert '<th scope="col" class="sheet-num"' in html
        assert f'<td class="sheet-num whitespace-nowrap">{numeric_value}</td>' in html


def test_teacher_sees_no_write_controls(teacher_client, branch):
    content = teacher_client.get(reverse("catalog:branch_list")).content.decode()

    assert reverse("catalog:branch_create") not in content
    assert reverse("catalog:branch_update", args=[branch.pk]) not in content
    assert reverse("catalog:branch_archive", args=[branch.pk]) not in content


@pytest.mark.parametrize("role", [Role.MANAGER, Role.SUPPORTER])
def test_other_roles_cannot_write(client, make_user, branch, role):
    client.force_login(make_user(f"user-{role}", role))

    assert client.get(reverse("catalog:branch_create")).status_code == 403
    assert client.post(reverse("catalog:branch_create"), {"name": "X"}).status_code == 403
    edit = reverse("catalog:branch_update", args=[branch.pk])
    assert client.post(edit, {"name": "Changed"}).status_code == 403
    branch.refresh_from_db()
    assert branch.name == "Saraev"


def test_teacher_cannot_write(teacher_client, branch):
    assert teacher_client.get(reverse("catalog:branch_create")).status_code == 403
    assert teacher_client.post(reverse("catalog:branch_create"), {"name": "X"}).status_code == 403
    edit = reverse("catalog:branch_update", args=[branch.pk])
    assert teacher_client.post(edit, {"name": "Changed"}).status_code == 403
    archive = reverse("catalog:branch_archive", args=[branch.pk])
    assert teacher_client.post(archive).status_code == 403
    branch.refresh_from_db()
    assert branch.name == "Saraev" and not branch.is_archived


def test_archive_and_restore_refuse_get(admin_client, branch):
    assert admin_client.get(reverse("catalog:branch_archive", args=[branch.pk])).status_code == 405


# --- admin CRUD -------------------------------------------------------------


def test_admin_creates_edits_archives_and_restores(admin_client):
    response = admin_client.post(
        reverse("catalog:branch_create"), {"name": "Univer", "address": "Campus"}
    )
    assert response.status_code == 302
    branch = Branch.objects.get(name="Univer")

    admin_client.post(
        reverse("catalog:branch_update", args=[branch.pk]),
        {"name": "Univer 2", "address": "", "record_version": record_version(branch)},
    )
    branch.refresh_from_db()
    assert branch.name == "Univer 2"

    admin_client.post(reverse("catalog:branch_archive", args=[branch.pk]))
    assert Branch.all_objects.get(pk=branch.pk).is_archived

    admin_client.post(reverse("catalog:branch_restore", args=[branch.pk]))
    assert not Branch.all_objects.get(pk=branch.pk).is_archived


def test_archive_via_view_records_actor_in_history(client, make_user, branch):
    admin = make_user("boss", Role.ADMIN)
    client.force_login(admin)

    client.post(reverse("catalog:branch_archive", args=[branch.pk]))

    latest = branch.history.first()
    assert latest.history_user == admin
    assert latest.archived_at is not None


def test_create_via_view_records_actor_in_history(client, make_user):
    admin = make_user("boss", Role.ADMIN)
    client.force_login(admin)

    client.post(reverse("catalog:direction_create"), {"name": "IELTS"})

    assert Direction.objects.get(name="IELTS").history.first().history_user == admin


def test_archive_keeps_query_string_on_redirect(admin_client, branch):
    url = reverse("catalog:branch_archive", args=[branch.pk]) + "?q=Sar&archived=1"

    response = admin_client.post(url)

    assert response.status_code == 302
    assert response.url == reverse("catalog:branch_list") + "?q=Sar&archived=1"


def test_archive_over_htmx_answers_with_hx_redirect(admin_client, branch):
    url = reverse("catalog:branch_archive", args=[branch.pk]) + "?q=Sar"

    response = admin_client.post(url, headers={"HX-Request": "true"})

    assert response.status_code == 200
    assert response["HX-Redirect"] == reverse("catalog:branch_list") + "?q=Sar"


def test_archived_rows_cannot_be_edited_until_restored(admin_client, make_user, branch):
    branch.archive(by=make_user())

    assert admin_client.get(reverse("catalog:branch_update", args=[branch.pk])).status_code == 404


# --- list behaviour ---------------------------------------------------------


def test_archived_rows_hidden_until_toggle(admin_client, make_user):
    Branch.objects.create(name="Kept branch")
    Branch.objects.create(name="Old branch").archive(by=make_user())
    url = reverse("catalog:branch_list")

    default = admin_client.get(url).content.decode()
    with_archive = admin_client.get(url, {"archived": "1"}).content.decode()

    assert "Kept branch" in default and "Old branch" not in default
    assert "Kept branch" in with_archive and "Old branch" in with_archive


def test_search(admin_client):
    Direction.objects.create(name="IELTS")
    Direction.objects.create(name="Maths")

    content = admin_client.get(reverse("catalog:direction_list"), {"q": "iel"}).content.decode()

    assert "IELTS" in content and "Maths" not in content


def test_room_branch_filter(admin_client, branch):
    other = Branch.objects.create(name="Univer")
    Room.objects.create(branch=branch, name="Room A1", capacity=12)
    Room.objects.create(branch=other, name="Room U9", capacity=8)

    content = admin_client.get(
        reverse("catalog:room_list"), {"branch": str(other.pk)}
    ).content.decode()

    assert "Room U9" in content and "Room A1" not in content


def test_unknown_filter_value_is_ignored(admin_client, branch):
    Room.objects.create(branch=branch, name="Room A1", capacity=12)

    response = admin_client.get(reverse("catalog:room_list"), {"branch": "not-a-pk"})

    assert response.status_code == 200
    assert "Room A1" in response.content.decode()


def test_level_direction_filter(admin_client):
    ielts, sat = Direction.objects.create(name="IELTS"), Direction.objects.create(name="SAT")
    Level.objects.create(direction=ielts, name="Upper-intermediate")
    Level.objects.create(direction=sat, name="Math 600")

    content = admin_client.get(
        reverse("catalog:level_list"), {"direction": str(sat.pk)}
    ).content.decode()

    assert "Math 600" in content and "Upper-intermediate" not in content


def test_empty_state(admin_client):
    response = admin_client.get(reverse("catalog:textbook_list"))
    content = response.content.decode()

    assert not response.context["rows"]
    assert str(response.context["empty_text"]) in content
    assert content.count(reverse("catalog:textbook_create")) == 2  # header + empty state


def test_pagination(admin_client):
    Direction.objects.bulk_create([Direction(name=f"D{i:02}") for i in range(30)])

    first = admin_client.get(reverse("catalog:direction_list"))
    second = admin_client.get(reverse("catalog:direction_list"), {"page": 2})

    assert len(first.context["rows"]) == 25
    assert len(second.context["rows"]) == 5


def test_sidebar_marks_current_section(admin_client):
    content = admin_client.get(reverse("catalog:room_list")).content.decode()

    assert f'href="{reverse("catalog:room_list")}"' in content
    assert 'aria-current="page"' in content


# --- validation -------------------------------------------------------------


def test_duplicate_name_is_a_form_error(admin_client, branch):
    response = admin_client.post(reverse("catalog:branch_create"), {"name": "Saraev"})

    assert response.status_code == 200
    assert response.context["form"].non_field_errors()
    assert Branch.objects.filter(name="Saraev").count() == 1


def test_duplicate_name_allowed_when_clash_is_archived(admin_client, make_user, branch):
    branch.archive(by=make_user())

    response = admin_client.post(reverse("catalog:branch_create"), {"name": "Saraev"})

    assert response.status_code == 302
    assert Branch.all_objects.filter(name="Saraev").count() == 2


def test_restore_into_reused_name_is_refused_with_message(admin_client, make_user, branch):
    # OO-009 / API-015
    branch.archive(by=make_user())
    Branch.objects.create(name="Saraev")

    response = admin_client.post(reverse("catalog:branch_restore", args=[branch.pk]))

    assert response.status_code == 302
    assert Branch.all_objects.get(pk=branch.pk).is_archived
    follow = admin_client.get(response.url)
    [message] = list(follow.context["messages"])
    assert message.level_tag == "error"


def test_editing_row_whose_parent_is_archived_keeps_parent(admin_client, make_user, branch):
    # OO-010
    room = Room.objects.create(branch=branch, name="1", capacity=10)
    branch.archive(by=make_user())

    response = admin_client.post(
        reverse("catalog:room_update", args=[room.pk]),
        {"branch": branch.pk, "name": "1A", "capacity": 12, "record_version": record_version(room)},
    )

    assert response.status_code == 302
    room.refresh_from_db()
    assert room.branch == branch and room.name == "1A"


def test_archived_parent_is_still_refused_for_other_rows(admin_client, make_user, branch):
    """The current-value exception applies only to the row being edited."""
    other = Branch.objects.create(name="Univer")
    room = Room.objects.create(branch=other, name="1", capacity=10)
    branch.archive(by=make_user())

    response = admin_client.post(
        reverse("catalog:room_update", args=[room.pk]),
        {"branch": branch.pk, "name": "1", "capacity": 10},
    )

    assert response.status_code == 200
    assert "branch" in response.context["form"].errors


def test_room_name_unique_per_branch_only(admin_client, branch):
    other = Branch.objects.create(name="Univer")
    Room.objects.create(branch=branch, name="1", capacity=10)
    create = reverse("catalog:room_create")

    same_branch = admin_client.post(create, {"branch": branch.pk, "name": "1", "capacity": 10})
    other_branch = admin_client.post(create, {"branch": other.pk, "name": "1", "capacity": 10})

    assert same_branch.status_code == 200 and same_branch.context["form"].errors
    assert other_branch.status_code == 302


@pytest.mark.parametrize("capacity", ["0", "-3", "abc"])
def test_room_capacity_must_be_positive(admin_client, branch, capacity):
    response = admin_client.post(
        reverse("catalog:room_create"), {"branch": branch.pk, "name": "1", "capacity": capacity}
    )

    assert response.status_code == 200
    assert "capacity" in response.context["form"].errors
    assert not Room.objects.exists()


def test_archived_branch_is_not_offered_for_new_rooms(admin_client, make_user, branch):
    branch.archive(by=make_user())

    response = admin_client.post(
        reverse("catalog:room_create"), {"branch": branch.pk, "name": "1", "capacity": 10}
    )

    assert "branch" in response.context["form"].errors


def test_textbook_direction_is_optional(admin_client):
    response = admin_client.post(reverse("catalog:textbook_create"), {"name": "Oxford Grammar 2"})

    assert response.status_code == 302
    assert Textbook.objects.get().direction is None
