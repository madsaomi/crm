from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class BillingConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.billing"
    verbose_name = _("Money")

    def ready(self) -> None:
        # Groups and students do not import this app: it plugs into their cards
        # and adds the «Debtors» link to the header (administrators and managers).
        from apps.groups.models import Enrollment, Group
        from apps.students.models import Student
        from apps.ui.card_regions import CardRegion, register_card_region

        from .roster import register as register_roster_columns

        register_roster_columns()
        from apps.ui.home import HomeStat, register_home_stat
        from apps.ui.navigation import MONEY, HeaderLink, register_header_link

        from .card_regions import (
            enrollment_billing_region,
            group_billing_region,
            student_billing_region,
        )
        from .home import debts_stat, received_stat
        from .policy import MONEY_ROLES
        from .realtime import register
        from .timeline import register_billing_timeline

        register()
        register_home_stat(
            HomeStat(key="debts", label=_("Debts"), roles=MONEY_ROLES, value=debts_stat, order=10)
        )
        register_home_stat(
            HomeStat(
                key="received",
                label=_("Received this month"),
                roles=MONEY_ROLES,
                value=received_stat,
                order=12,
            )
        )
        register_header_link(
            HeaderLink(
                key="billing",
                label=_("Debtors"),
                url_name="billing:debtor_list",
                roles=MONEY_ROLES,
                group=MONEY,
                nav_key="debtors",
                order=10,
                icon="cash",
            )
        )
        register_header_link(
            HeaderLink(
                key="billing",
                label=_("Payments"),
                url_name="billing:payment_list",
                roles=MONEY_ROLES,
                group=MONEY,
                nav_key="payments",
                order=20,
                icon="receipt",
            )
        )
        register_card_region(
            CardRegion(
                key="billing",
                model=Group,
                template_name="billing/group_billing_region.html",
                fragment_id="group-billing",
                build=group_billing_region,
                order=30,
            )
        )
        register_card_region(
            CardRegion(
                key="billing",
                model=Enrollment,
                template_name="billing/student_billing_region.html",
                fragment_id="student-billing",
                build=enrollment_billing_region,
                order=30,
            )
        )
        register_card_region(
            CardRegion(
                key="billing",
                model=Student,
                template_name="billing/student_billing_region.html",
                fragment_id="student-billing",
                build=student_billing_region,
                order=12,
            )
        )
        register_billing_timeline()
