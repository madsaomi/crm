from django.apps import AppConfig


class TestAppConfig(AppConfig):
    """Installed only by config.settings.test."""

    name = "tests.testapp"
    label = "testapp"
