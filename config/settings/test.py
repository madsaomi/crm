"""Settings for the automated test suite.

Tests run against PostgreSQL by default (``docker compose run --rm web pytest``).
Set ``TEST_DATABASE_URL=sqlite:///:memory:`` to run them on a machine without
the Docker database. That override exists for tests only and is never used
by dev or prod settings.
"""

from .base import *  # noqa: F403
from .base import INSTALLED_APPS, env

DATABASES = {"default": env.db("TEST_DATABASE_URL", default=env("DATABASE_URL"))}

# A concrete model used only by tests to exercise the abstract core models.
INSTALLED_APPS = [*INSTALLED_APPS, "tests.testapp"]

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

CHANNEL_LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}
REDIS_URL = None
