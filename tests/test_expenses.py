from datetime import date
from io import BytesIO

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import translation
from openpyxl import load_workbook

from apps.accounts.roles import MONEY_ROLES, Role
from apps.audit.models import AuditEvent
from apps.billing.models import Payment, PaymentMethod
from apps.billing.services import archive_payment
from apps.catalog.models import Branch
from apps.core.money import format_sum
from apps.core.versions import record_version
from apps.expenses import services
from apps.expenses.models import Expense, ExpenseCategory
from apps.expenses.reporting import Totals, profit_report
from apps.students.models import Student
from apps.ui.home import stats_for

pytestmark = pytest.mark.django_db
MARCH = date(2024, 3, 1)
APRIL = date(2024, 4, 1)


def url(screen, expense=None):
    return reverse(f"expenses:{screen}", args=[expense.pk] if expense else [])


@pytest.fixture(autouse=True)
def russian_ui():
    with translation.override("ru"):
        yield


@pytest.fixture
def admin(make_user):
    return make_user("admin", Role.ADMIN)


def expense_for(actor, **fields):
    return services.save_expense(
        Expense(
            **{
                "spent_on": MARCH,
                "amount": 100,
                "category": ExpenseCategory.RENT,
                "method": PaymentMethod.CASH,
                **fields,
            }
        ),
        by=actor,
    )


def payment_for(actor, student, amount, paid_on=MARCH):
    return Payment.objects.create(
        student=student,
        amount=amount,
        paid_on=paid_on,
        method=PaymentMethod.CASH,
        received_by=actor,
    )


@pytest.mark.parametrize("amount", [0, -1])
def test_amount_must_be_positive(admin, amount):
    with pytest.raises(ValidationError) as error:
        expense_for(admin, amount=amount)
    assert "amount" in error.value.message_dict
    with pytest.raises(IntegrityError), transaction.atomic():
        Expense.objects.create(
            amount=amount,
            spent_on=MARCH,
            category=ExpenseCategory.RENT,
            method=PaymentMethod.CASH,
            paid_by=admin,
        )


def test_other_requires_nonblank_description(admin):
    with pytest.raises(ValidationError) as error:
        expense_for(admin, category=ExpenseCategory.OTHER, description="   ")
    assert "description" in error.value.message_dict
    expense = expense_for(admin, category=ExpenseCategory.OTHER, description="  Repairs  ")
    assert expense.description == "Repairs"


@pytest.mark.parametrize("role", list(Role))
def test_screens_menu_and_home_follow_roles(client, admin, make_user, role):
    expense = expense_for(admin)
    client.force_login(make_user("staff", role))
    allowed = role in MONEY_ROLES
    expected_status = 200 if allowed else 403
    for screen in ("expense_list", "expense_create", "profit_report"):
        assert client.get(url(screen)).status_code == expected_status
    for screen in ("expense_detail", "expense_update"):
        assert client.get(url(screen, expense)).status_code == expected_status
    if not allowed:
        for screen in ("expense_archive", "expense_restore"):
            assert client.post(url(screen, expense)).status_code == 403

    assert client.get(url("expense_export")).status_code == (200 if role == Role.ADMIN else 403)
    home = client.get(reverse("dashboard:home"))
    assert home.status_code == 200
    for screen in ("expense_list", "profit_report"):
        assert (f'href="{url(screen)}"' in home.content.decode()) is allowed
    assert ("Прибыль за месяц" in home.content.decode()) is allowed


def test_list_filters_total_all_pages_and_export(client, admin):
    client.force_login(admin)
    branch = Branch.objects.create(name="East")
    for _index in range(26):
        expense_for(admin, branch=branch, amount=100, description="Rent invoice")
    expense_for(admin, branch=branch, category=ExpenseCategory.SALARY)
    expense_for(admin, branch=branch, spent_on=APRIL)
    expense_for(admin, amount=44)
    services.archive_expense(expense_for(admin, branch=branch, amount=60), by=admin)

    filters = {"month": "2024-03", "branch": branch.pk, "category": "rent"}
    response = client.get(url("expense_list"), filters)
    assert response.status_code == 200
    assert response.context["paginator"].count == 26
    assert len(response.context["rows"]) == 25
    assert response.context["list_total"]["value"] == format_sum(2600)
    assert "<tfoot>" in response.content.decode()
    second = client.get(url("expense_list"), {**filters, "page": 2})
    assert second.context["list_total"]["value"] == format_sum(2600)
    with_archive = client.get(url("expense_list"), {**filters, "archived": 1})
    assert with_archive.context["list_total"]["value"] == format_sum(2660)
    center = client.get(url("expense_list"), {"month": "2024-03", "branch": "center"})
    assert center.context["list_total"]["value"] == format_sum(44)

    response = client.get(response.context["export_url"])
    workbook = load_workbook(BytesIO(b"".join(response.streaming_content)), read_only=True)
    rows = list(workbook.active.values)
    workbook.close()
    assert len(rows) == 27
    assert {row[-2] for row in rows[1:]} == {"Rent invoice"}
    event = AuditEvent.objects.get(kind="export", target="expenses.expense")
    assert event.details["filters"]["month"] == "2024-03"
    assert event.details["row_count"] == 26


def test_expense_list_formats_date_and_aligns_amount_and_footer(client, admin):
    client.force_login(admin)
    expense = expense_for(admin)

    html = client.get(url("expense_list"), {"month": "2024-03"}).content.decode()
    body, footer = html.split("<tfoot>", 1)
    assert (
        f'<td class="whitespace-nowrap"><a href="{expense.get_absolute_url()}" class="link">'
        f"{MARCH:%d.%m.%Y}</a></td>" in body
    )
    assert f'<td class="sheet-num whitespace-nowrap">{format_sum(100)}</td>' in body
    assert "Итого по выбранным фильтрам" in footer.split("</tfoot>", 1)[0]
    assert f'<td class="sheet-num whitespace-nowrap">{format_sum(100)}</td>' in footer


def test_expense_list_queries_do_not_grow(client, admin):
    client.force_login(admin)
    expense_for(admin)
    list_url = f"{url('expense_list')}?month=2024-03"

    def count():
        with CaptureQueriesContext(connection) as queries:
            assert client.get(list_url).status_code == 200
        return len(queries.captured_queries)

    before = count()
    for number in range(5):
        expense_for(admin, description=f"Ещё {number}")

    assert count() == before


def test_month_defaults_and_empty_total(client, admin, monkeypatch):
    client.force_login(admin)
    monkeypatch.setattr("apps.expenses.views.timezone.localdate", lambda *args, **kwargs: APRIL)
    expense_for(admin, amount=20)
    expense_for(admin, spent_on=APRIL, amount=45)
    response = client.get(url("expense_list"))
    assert response.context["expense_month"] == "2024-04"
    assert response.context["list_total"]["value"] == format_sum(45)
    empty = client.get(url("expense_list"), {"month": "2024-05"})
    assert empty.context["list_total"]["value"] == format_sum(0)
    footer = empty.content.decode().split("<tfoot>", 1)[1].split("</tfoot>", 1)[0]
    assert "Итого по выбранным фильтрам" in footer
    assert f'<td class="sheet-num whitespace-nowrap">{format_sum(0)}</td>' in footer
    assert client.get(url("profit_report")).context["year"] == 2024


def test_annual_profit_uses_only_active_rows_and_explains_branch_filter(client, admin):
    student = Student.objects.create(first_name="Test", last_name="Student")
    east = Branch.objects.create(name="East")
    west = Branch.objects.create(name="West")
    payment_for(admin, student, 200)
    payment_for(admin, student, 120, APRIL)
    payment_for(admin, student, 999, date(2025, 1, 1))
    cancelled = payment_for(admin, student, 300)
    archive_payment(cancelled, reason="Duplicate", by=admin)
    payment_for(admin, student, 400).archive(by=admin)
    expense_for(admin, branch=east, amount=230)
    expense_for(admin, branch=east, amount=50, category=ExpenseCategory.UTILITIES)
    expense_for(admin, branch=west, amount=40)
    expense_for(admin, amount=30)
    services.archive_expense(expense_for(admin, branch=east, amount=90), by=admin)

    rows, year = profit_report(2024)
    assert len(rows) == 12
    assert rows[0].totals == Totals(0, 0)
    assert rows[2].month == MARCH
    assert rows[2].totals == Totals(200, 350)
    assert rows[2].categories == {ExpenseCategory.RENT: 300, ExpenseCategory.UTILITIES: 50}
    assert rows[3].totals == Totals(120, 0)
    assert year == Totals(320, 350)
    assert year.profit == -30

    client.force_login(admin)
    response = client.get(url("profit_report"), {"year": 2024, "branch": east.pk})
    assert response.status_code == 200
    march = response.context["rows"][2]
    assert march["totals"]["received"] == format_sum(200)
    assert march["totals"]["spent"] == format_sum(280)
    html = response.content.decode()
    assert f'text-danger">{format_sum(-80)}' in html
    assert "не прибыль филиала" in html
    assert "Коммунальные" in html
    assert "Итого за год" in html


def test_annual_report_tiles_and_numeric_table(client, admin):
    client.force_login(admin)
    student = Student.objects.create(first_name="Test", last_name="Student")
    payment_for(admin, student, 200)
    expense_for(admin, amount=250)
    payment_for(admin, student, 900, date(2025, 1, 1))

    html = client.get(url("profit_report"), {"year": 2024}).content.decode()
    tiles, table = html.split('<table class="sheet">', 1)
    assert tiles.count("card card-padded stat-tile") == 3
    assert "stat-grid" in tiles
    for label, total in (("Поступило (весь центр)", 200), ("Расходы", 250), ("Прибыль", -50)):
        assert f'class="text-sm text-muted">{label}</span>' in tiles
        assert f">{format_sum(total)}</span>" in tiles
    assert f'text-danger">{format_sum(-50)}</span>' in tiles
    assert table.count('<tr class="text-muted">') == 11
    assert f'<td class="sheet-num whitespace-nowrap text-danger">{format_sum(-50)}</td>' in table
    footer = table.split("<tfoot>", 1)[1]
    assert '<tr class="font-semibold">' in footer
    assert f'<td class="sheet-num whitespace-nowrap">{format_sum(200)}</td>' in footer


@pytest.mark.parametrize("screen", ["expense_create", "expense_update"])
def test_expense_form_uses_section_grid_and_radio_choices(client, admin, screen):
    client.force_login(admin)
    expense = expense_for(admin) if screen == "expense_update" else None
    response = client.get(url(screen, expense))
    assert response.status_code == 200
    [(title, fields)] = response.context["form"].layout_sections
    assert str(title) == "Сведения о расходе"
    assert [(field.name, wide) for field, wide in fields] == [
        ("spent_on", False),
        ("amount", False),
        ("category", False),
        ("branch", False),
        ("description", True),
        ("method", True),
    ]
    html = response.content.decode()
    assert 'class="form-section-grid"' in html
    assert html.count('type="radio" name="method"') == len(PaymentMethod.choices)
    assert "flex flex-wrap gap-x-5 gap-y-1" in html


def test_report_query_count_is_constant(client, admin):
    student = Student.objects.create(first_name="Test", last_name="Student")
    client.force_login(admin)
    filters = {"year": 2024}
    with CaptureQueriesContext(connection) as small:
        assert client.get(url("profit_report"), filters).status_code == 200
    for month in range(1, 13):
        day = date(2024, month, 1)
        expense_for(admin, spent_on=day)
        payment_for(admin, student, 200, day)
    with CaptureQueriesContext(connection) as large:
        assert client.get(url("profit_report"), filters).status_code == 200
    assert len(small) == len(large)


def test_home_tile_shows_fixed_month_profit_with_alert(admin):
    expense_for(admin, amount=220)
    expense_for(admin, spent_on=APRIL, amount=1000)
    student = Student.objects.create(first_name="Test", last_name="Student")
    payment_for(admin, student, 100)
    tile = next(
        stat.value
        for stat in stats_for(admin, date(2024, 3, 20))
        if stat.value.url == url("profit_report")
    )
    assert tile.value == format_sum(-120)
    assert tile.alert


def test_stale_edit_keeps_first_editor_and_history(client, admin, make_user):
    manager = make_user("manager", Role.MANAGER)
    client.force_login(manager)
    data = {"spent_on": MARCH.isoformat(), "amount": "100", "category": "rent", "method": "cash"}
    created = client.post(url("expense_create"), data)
    assert created.status_code == 302
    expense = Expense.objects.get()
    assert expense.paid_by == manager
    version = record_version(expense)
    edit_url = url("expense_update", expense)
    assert version in client.get(edit_url).content.decode()

    client.force_login(admin)
    missing_version = client.post(edit_url, {**data, "amount": 300})
    assert missing_version.context["form"].non_field_errors().as_data()[0].code == "stale_record"
    saved = client.post(edit_url, {**data, "amount": 150, "record_version": version})
    assert saved.status_code == 302
    client.force_login(manager)
    stale = client.post(edit_url, {**data, "amount": 200, "record_version": version})
    assert stale.status_code == 200
    assert stale.context["form"].non_field_errors().as_data()[0].code == "stale_record"
    expense.refresh_from_db()
    assert expense.amount == 150
    assert expense.paid_by == manager
    assert list(expense.history.values_list("history_user_id", flat=True)) == [admin.pk, manager.pk]

    assert client.post(url("expense_archive", expense)).status_code == 302
    assert not Expense.objects.filter(pk=expense.pk).exists()
    assert client.post(url("expense_restore", expense)).status_code == 403
    with pytest.raises(PermissionDenied):
        services.restore_expense(expense, by=manager)
    client.force_login(admin)
    assert client.post(url("expense_restore", expense)).status_code == 302
    assert Expense.objects.filter(pk=expense.pk).exists()
