from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class ExpensesConfig(AppConfig):
    name = "apps.expenses"
    verbose_name = _("Expenses")

    def ready(self):
        from apps.accounts.roles import MONEY_ROLES
        from apps.ui.home import HomeStat, register_home_stat
        from apps.ui.navigation import MONEY, HeaderLink, register_header_link

        from .home import profit_stat

        register_home_stat(
            HomeStat(
                key="profit",
                label=_("Profit this month"),
                roles=MONEY_ROLES,
                value=profit_stat,
                order=15,
            )
        )
        register_header_link(
            HeaderLink(
                key="expenses",
                nav_key="expenses",
                label=_("Expenses"),
                url_name="expenses:expense_list",
                roles=MONEY_ROLES,
                group=MONEY,
                order=30,
                icon="receipt-2",
            )
        )
        register_header_link(
            HeaderLink(
                key="expenses",
                nav_key="profit",
                label=_("Profit"),
                url_name="expenses:profit_report",
                roles=MONEY_ROLES,
                group=MONEY,
                order=40,
                icon="chart-bar",
            )
        )
