from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class StaffConfig(AppConfig):
    name = "apps.staff"
    verbose_name = _("Staff")

    def ready(self) -> None:
        from apps.ui.navigation import ADMIN, HeaderLink, register_header_link

        from .policy import STAFF_READ_ROLES

        register_header_link(
            HeaderLink(
                key="staff",
                label=_("Staff"),
                url_name="staff:list",
                roles=STAFF_READ_ROLES,
                group=ADMIN,
                order=20,
                icon="id-badge-2",
            )
        )
