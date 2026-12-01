from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class GroupsConfig(AppConfig):
    name = "apps.groups"
    verbose_name = _("Groups")

    def ready(self) -> None:
        # The students app must not import this one, so groups plugs into it:
        # which students a teacher sees, and the «Groups» region of the card.
        from apps.students.models import Student
        from apps.students.policy import register_teacher_student_scope
        from apps.ui.card_regions import CardRegion, register_card_region
        from apps.ui.navigation import HeaderLink, register_header_link

        from .policy import teacher_students
        from .student_card import student_groups_region
        from .views import GroupSection

        register_header_link(
            HeaderLink(
                key=GroupSection.section_key,
                label=_("Groups"),
                url_name="groups:group_list",
                roles=GroupSection.read_roles,
                order=20,
                icon="users-group",
            )
        )
        register_teacher_student_scope(teacher_students)
        register_card_region(
            CardRegion(
                key="groups",
                model=Student,
                template_name="groups/student_groups_region.html",
                build=student_groups_region,
                order=10,
            )
        )
