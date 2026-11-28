import pytest

from apps.accounts.roles import Role


@pytest.fixture
def make_user(django_user_model):
    def _make(username: str = "user", role: Role = Role.TEACHER, **extra):
        return django_user_model.objects.create_user(
            username=username, password="pass-12345", role=role, **extra
        )

    return _make
