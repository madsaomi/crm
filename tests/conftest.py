import pytest
from django.db import connection
from django.db.models import QuerySet

from apps.accounts.roles import Role

# The project's one lock order (plans/CONVENTIONS.md, «Сервисы и блокировки»).
LOCK_ORDER = (
    "groups.enrollment",
    "students.student",
    "contracts.contract",
    "groups.group",
    "attendance.lesson",
    "attendance.attendance",
    "catchups.catchup",
    "billing.discount",
    "billing.charge",
    "billing.payment",
    "groups.roombooking",
    "catalog.room",
    "accounts.user",
    "waitlist.application",
    "tasks.task",
    "expenses.expense",
)


class LockedModels(list):
    """Models whose rows were locked with ``select_for_update()``, in call order."""

    def assert_in_order(self) -> None:
        ranks = [LOCK_ORDER.index(model._meta.label_lower) for model in self]
        assert ranks == sorted(ranks), [model.__name__ for model in self]


@pytest.fixture
def locked_models(monkeypatch):
    """Records the model of every ``select_for_update()`` queryset."""
    locked = LockedModels()
    original = QuerySet.select_for_update

    def spy(self, *args, **kwargs):
        locked.append(self.model)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(QuerySet, "select_for_update", spy)
    return locked


@pytest.fixture
def unicode_casefold():
    """Needs a database whose ``iexact`` folds non-ASCII case.

    PostgreSQL (the CRM's database) does; SQLite only folds ASCII, so a
    Cyrillic name lookup like «каримов» vs «Каримов» misses there. The
    SQLite fallback (``TEST_DATABASE_URL=sqlite:///:memory:``) skips those.
    """
    if connection.vendor == "sqlite":
        pytest.skip("SQLite does not fold Cyrillic case in iexact; run on PostgreSQL")


@pytest.fixture
def make_user(django_user_model):
    def _make(username: str = "user", role: Role = Role.TEACHER, **extra):
        return django_user_model.objects.create_user(
            username=username, password="pass-12345", role=role, **extra
        )

    return _make


@pytest.fixture
def admin_client_factory(client, make_user):
    """A test client signed in as a CRM administrator (not a Django superuser)."""

    def _make():
        client.force_login(make_user("crm-admin", Role.ADMIN))
        return client

    return _make


@pytest.fixture
def admin_client(client, make_user):
    """A test client signed in as a CRM administrator (not a Django superuser)."""
    client.force_login(make_user("admin", Role.ADMIN))
    return client
