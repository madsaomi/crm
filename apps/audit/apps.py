from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class AuditConfig(AppConfig):
    name = "apps.audit"
    verbose_name = _("Audit log")

    def ready(self) -> None:
        from apps.accounts.roles import Role
        from apps.ui.navigation import HeaderLink, register_header_link

        from . import receivers  # noqa: F401

        register_header_link(
            HeaderLink(
                key="audit",
                label=_("Audit log"),
                url_name="audit:journal",
                roles=(Role.ADMIN,),
                order=95,
                icon="clipboard-list",
            )
        )
