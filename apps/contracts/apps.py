from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class ContractsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.contracts"
    verbose_name = _("Contracts")

    def ready(self) -> None:
        # Students do not import this app: it plugs into the student card
        # (administrators and managers only, like money).
        from apps.students.models import Student
        from apps.ui.card_regions import CardRegion, register_card_region

        from .card_regions import student_contracts_region
        from .timeline import register_contracts_timeline

        register_card_region(
            CardRegion(
                key="contracts",
                model=Student,
                template_name="contracts/student_contracts_region.html",
                build=student_contracts_region,
                order=40,
            )
        )
        register_contracts_timeline()
