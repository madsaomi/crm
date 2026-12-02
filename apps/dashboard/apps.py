from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class DashboardConfig(AppConfig):
    name = "apps.dashboard"
    verbose_name = _("Dashboard")

    def ready(self) -> None:
        from apps.accounts.roles import Role
        from apps.ui.navigation import HOME, HeaderLink, register_header_link

        register_header_link(
            HeaderLink(
                key="home",
                label=_("Home"),
                url_name="dashboard:home",
                roles=tuple(Role),
                group=HOME,
                icon="home",
            )
        )
