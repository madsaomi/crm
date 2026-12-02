from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class StudentsConfig(AppConfig):
    name = "apps.students"
    verbose_name = _("Students")

    def ready(self) -> None:
        from apps.realtime.topics import record_access, register_topic_access
        from apps.ui.card_regions import CardRegion, register_card_region
        from apps.ui.navigation import PEOPLE, HeaderLink, register_header_link
        from apps.ui.search import SearchProvider, register_search_provider

        from .models import Student
        from .policy import visible_students
        from .quick_search import search_students
        from .timeline_sources import register_student_timeline, student_timeline_region
        from .views import StudentSection

        register_search_provider(
            SearchProvider(
                key="students",
                label=_("Students"),
                roles=StudentSection.read_roles,
                search=search_students,
                order=10,
                icon="users",
            )
        )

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
        register_student_timeline()
        register_card_region(
            CardRegion(
                key="timeline",
                model=Student,
                template_name="students/timeline_region.html",
                fragment_id="student-timeline",
                build=student_timeline_region,
                order=200,
                full_width=True,
            )
        )
