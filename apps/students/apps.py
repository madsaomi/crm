from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class StudentsConfig(AppConfig):
    name = "apps.students"
    verbose_name = _("Students")

    def ready(self) -> None:
        from apps.ui.navigation import HeaderLink, register_header_link

        from .views import StudentSection

        register_header_link(
            HeaderLink(
                key=StudentSection.section_key,
                label=_("Students"),
                url_name="students:student_list",
                roles=StudentSection.read_roles,
                order=10,
                icon="users",
            )
        )
