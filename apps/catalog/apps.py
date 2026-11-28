from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class CatalogConfig(AppConfig):
    name = "apps.catalog"
    verbose_name = _("Reference data")

    def ready(self) -> None:
        from . import signals  # noqa: F401  (registers the staff-assignment guard)
