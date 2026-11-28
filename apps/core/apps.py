from django.apps import AppConfig
from django.contrib.admin import apps as admin_apps
from django.utils.translation import gettext_lazy as _


class CoreConfig(AppConfig):
    default = True  # this module also defines the admin config below
    name = "apps.core"
    verbose_name = _("Core")

    def ready(self) -> None:
        from . import checks  # noqa: F401  (registers system checks)


class SuperuserAdminConfig(admin_apps.AdminConfig):
    """Django admin restricted to superusers; see ``apps.core.admin_site``."""

    default = False
    default_site = "apps.core.admin_site.SuperuserAdminSite"
