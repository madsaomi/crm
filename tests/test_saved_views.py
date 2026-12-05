from datetime import date
from io import BytesIO
from urllib.parse import parse_qs

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from openpyxl import load_workbook

from apps.accounts.roles import Role
from apps.audit.models import AuditEvent
from apps.billing.models import PaymentMethod
from apps.catalog.models import Branch
from apps.expenses.models import Expense, ExpenseCategory
from apps.expenses.views import ExpenseListView
from apps.ui.models import SavedView

pytestmark = pytest.mark.django_db


def save(client, url, name, *, shared=False):
    data = {"saved_view_action": "save", "name": name}
    if shared:  # an unticked checkbox is not sent at all
        data["shared"] = "on"
    return client.post(url, data)


def remove(client, url, view):
    return client.post(url, {"saved_view_action": "delete", "saved_view_id": view.pk})


def items(response):
    assert response.status_code == 200
    return response.context["saved_views"]["items"]


def expense(owner, branch, description, *, category=ExpenseCategory.RENT):
    return Expense.objects.create(
        paid_by=owner,
        branch=branch,
        description=description,
        category=category,
        spent_on=date(2024, 3, 1),
        method=PaymentMethod.CASH,
        amount=100,
    )


def workbook_rows(response):
    assert response.status_code == 200
    book = load_workbook(BytesIO(b"".join(response.streaming_content)), read_only=True)
    try:
        return list(book.active.values)
    finally:
        book.close()


def test_save_open_and_match_current_list(client, make_user):
    manager = make_user(role=Role.MANAGER)
    client.force_login(manager)
    url = reverse("students:student_list")
    response = save(client, f"{url}?sort=-0&q=+Alice+&archived=1&page=2&ids=5&foreign=1", "Alice")
    view = SavedView.objects.get(owner=manager, list_key="students:student_list", name="Alice")
    assert response.status_code == 302
    assert parse_qs(view.query) == {"q": ["Alice"], "sort": ["-0"], "archived": ["1"]}
    assert view.history.get().history_user == manager
    [item] = items(client.get(f"{url}?q=Alice&foreign=2&archived=1&sort=-0"))
    assert item["active"]
    assert response["Location"] == item["url"]
    [opened] = items(client.get(item["url"]))
    assert opened["active"]
    assert not items(client.get(reverse("groups:group_list")))
    assert save(client, f"{url}?q=Bob", "Alice").status_code == 302
    assert SavedView.objects.count() == 1
    view.refresh_from_db()
    assert parse_qs(view.query)["q"] == ["Alice"]


def test_save_expense_month_and_filter(client, make_user):
    client.force_login(make_user(role=Role.MANAGER))
    url = reverse("expenses:expense_list")
    assert save(client, f"{url}?category=rent&month=2024-03&q=unused", "Rent").status_code == 302
    assert parse_qs(SavedView.objects.get().query) == {"category": ["rent"], "month": ["2024-03"]}
    assert items(client.get(f"{url}?month=2024-03&category=rent"))[0]["active"]


def test_private_and_shared_permissions(client, make_user):
    admin = make_user("admin", Role.ADMIN)
    other_admin = make_user("other-admin", Role.ADMIN)
    manager = make_user("manager", Role.MANAGER)
    url = reverse("students:student_list")
    client.force_login(manager)
    assert save(client, url, "Private").status_code == 302
    private = SavedView.objects.get()
    assert save(client, url, "Public", shared=True).status_code == 403
    client.force_login(admin)
    assert not items(client.get(url))
    assert remove(client, url, private).status_code == 404
    assert save(client, url, "Public", shared=True).status_code == 302
    shared = SavedView.objects.get(shared=True)
    client.force_login(manager)
    assert {item["id"]: item["can_delete"] for item in items(client.get(url))} == {
        private.pk: True,
        shared.pk: False,
    }
    assert remove(client, url, shared).status_code == 404
    assert remove(client, reverse("groups:group_list"), private).status_code == 404
    assert remove(client, url, private).status_code == 302
    assert private.history.first().history_user == manager
    assert save(client, url, "Private").status_code == 302
    client.force_login(other_admin)
    assert remove(client, url, shared).status_code == 302
    assert not SavedView.objects.filter(shared=True).exists()


def test_list_access_and_csrf(client, make_user):
    teacher = make_user(role=Role.TEACHER)
    client.force_login(teacher)
    assert save(client, reverse("billing:debtor_list"), "Forbidden").status_code == 403
    protected = Client(enforce_csrf_checks=True)
    protected.force_login(teacher)
    assert save(protected, reverse("students:student_list"), "No token").status_code == 403
    protected.force_login(make_user("admin", Role.ADMIN))
    url = reverse("students:student_export")
    assert protected.post(url, {"ids": "1"}).status_code == 403
    assert not SavedView.objects.exists()


def test_selected_export_respects_filters_and_scope(client, make_user, monkeypatch):
    admin = make_user(role=Role.ADMIN)
    client.force_login(admin)
    east = Branch.objects.create(name="East")
    west = Branch.objects.create(name="West")
    selected = expense(admin, east, "Selected expense")
    expense(admin, east, "Not selected")
    out_of_scope = expense(admin, west, "Other branch")
    filtered = expense(admin, east, "Other category", category=ExpenseCategory.SALARY)
    archived = expense(admin, east, "Archived expense")
    archived.archive(by=admin)
    monkeypatch.setattr(
        ExpenseListView,
        "scope_queryset",
        classmethod(lambda cls, queryset, user: queryset.filter(branch=east)),
    )
    screen = client.get(reverse("expenses:expense_list"), {"month": "2024-03", "category": "rent"})
    assert screen.status_code == 200
    assert b"data-select-row" in screen.content
    [action] = screen.context["bulk_actions"]
    ids = ",".join(str(record.pk) for record in (selected, out_of_scope, filtered, archived))
    rows = workbook_rows(client.post(action.url, {"ids": ids}))
    assert rows[0] == tuple(str(column.label) for column in screen.context["columns"])
    assert [row[-2] for row in rows[1:]] == ["Selected expense"]
    assert AuditEvent.objects.get(kind="export").details["row_count"] == 1

    client.force_login(make_user("manager", Role.MANAGER))
    screen = client.get(reverse("expenses:expense_list"), {"month": "2024-03"})
    assert not screen.context["bulk_actions"]
    assert b"data-select-row" not in screen.content
    assert client.post(action.url, {"ids": ids}).status_code == 403
    client.force_login(make_user("teacher", Role.TEACHER))
    assert client.post(action.url, {"ids": ids}).status_code == 403


@pytest.mark.parametrize("ids", ["", "1,,2", "-2", "12x", "9223372036854775808", "1," * 1000 + "1"])
def test_selected_export_rejects_invalid_ids(client, make_user, ids):
    client.force_login(make_user(role=Role.ADMIN))
    assert client.get(reverse("students:student_export"), {"ids": ids}).status_code == 400
    assert not AuditEvent.objects.filter(kind="export").exists()


def test_selected_export_accepts_1000_ids(client, make_user):
    client.force_login(make_user(role=Role.ADMIN))
    ids = ",".join(str(pk) for pk in range(1, 1001))
    rows = workbook_rows(client.get(reverse("students:student_export"), {"ids": ids}))
    assert len(rows) == 1


def test_selected_export_query_count_does_not_grow_per_row(client, make_user):
    admin = make_user(role=Role.ADMIN)
    client.force_login(admin)
    branch = Branch.objects.create(name="East")
    records = [expense(admin, branch, f"Expense {index}") for index in range(12)]
    url = reverse("expenses:expense_export") + "?month=2024-03"

    def query_count(selected):
        ids = ",".join(str(record.pk) for record in selected)
        with CaptureQueriesContext(connection) as queries:
            assert len(workbook_rows(client.post(url, {"ids": ids}))) == len(selected) + 1
        return len(queries)

    assert query_count(records[:1]) == query_count(records)


def test_a_shared_view_hides_a_search_the_reader_cannot_make(client, make_user):
    """A phone search saved by an admin is not shown to a teacher (audit 3)."""
    admin = make_user("admin", Role.ADMIN)
    teacher = make_user("teacher", Role.TEACHER)
    url = reverse("students:student_list")
    SavedView.objects.create(
        owner=admin,
        list_key="students:student_list",
        name="По телефону",
        query="q=934856080",
        shared=True,
    )

    client.force_login(teacher)
    [item] = items(client.get(url))
    assert item["name"] == "По телефону"
    assert "934856080" not in item["url"]
    assert "934856080" not in client.get(url).content.decode()

    client.force_login(admin)
    [item] = items(client.get(url))
    assert "934856080" in item["url"]


def test_saved_view_chips_use_one_query(client, make_user):
    admin = make_user(role=Role.ADMIN)
    client.force_login(admin)
    for number in range(15):
        SavedView.objects.create(owner=admin, list_key="students:student_list", name=str(number))
    url = reverse("students:student_list")
    with CaptureQueriesContext(connection) as queries:
        assert len(items(client.get(url))) == 15
    assert sum('FROM "ui_savedview"' in query["sql"] for query in queries) == 1
