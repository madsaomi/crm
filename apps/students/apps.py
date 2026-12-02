from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class StudentsConfig(AppConfig):
    name = "apps.students"
    verbose_name = _("Students")

    def ready(self) -> None:
        from apps.realtime.topics import record_access, register_topic_access
        from apps.ui.navigation import PEOPLE, HeaderLink, register_header_link

        from .models import Student
        from .policy import visible_students
        from .views import StudentSection

        register_topic_access(Student._meta.label_lower, record_access(Student, visible_students))
        register_header_link(
            HeaderLink(
                key=StudentSection.section_key,
                label=_("Students"),
                url_name="students:student_list",
                roles=StudentSection.read_roles,
                group=PEOPLE,
                order=10,
                icon="users",
            )
        )
