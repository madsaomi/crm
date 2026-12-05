from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class ManagerHomeConfig(AppConfig):
    """The manager's «My groups» panel on the home page.

    It reads several sections (groups, attendance, billing, contracts), so it
    is an app of its own at the top of the dependency chain instead of code
    inside ``dashboard``: the home page stays a shell that shows what apps
    register (``apps.ui.home``).
    """

    name = "apps.manager_home"
    verbose_name = _("Manager home")

    def ready(self) -> None:
        from apps.accounts.roles import Role
        from apps.ui.home import HomePanel, register_home_panel

        from .my_groups import my_groups_panel

        register_home_panel(
            HomePanel(
                key="my-groups",
                roles=(Role.MANAGER,),
                template_name="manager_home/my_groups.html",
                build=my_groups_panel,
                order=50,
                wide=True,
            )
        )
