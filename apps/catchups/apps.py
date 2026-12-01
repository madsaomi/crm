from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class CatchUpsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.catchups"
    verbose_name = _("Catch-ups")

    def ready(self) -> None:
        # Students do not import this app: it plugs into the student card and
        # adds the «Catch-ups» link to the header (administrators, managers and
        # supporters).
        from apps.students.models import Student
        from apps.ui.card_regions import CardRegion, register_card_region
        from apps.ui.navigation import HeaderLink, register_header_link

        from .card_regions import student_catchups_region
        from .policy import READ_ROLES

        register_header_link(
            HeaderLink(
                key="catchups",
                label=_("Catch-ups"),
                url_name="catchups:queue",
                roles=READ_ROLES,
                order=45,
                icon="rotate-clockwise",
            )
        )
        register_card_region(
            CardRegion(
                key="catchups",
                model=Student,
                template_name="catchups/student_catchups_region.html",
                build=student_catchups_region,
                order=35,
            )
        )
