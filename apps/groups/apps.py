from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class GroupsConfig(AppConfig):
    name = "apps.groups"
    verbose_name = _("Groups")

    def ready(self) -> None:
        # The students app must not import this one, so groups plugs into it:
        # which students a teacher sees, and the «Groups» region of the card.
        from apps.realtime.topics import record_access, register_topic_access
        from apps.students.archiving import register_archive_guard
        from apps.students.models import Student
        from apps.students.policy import register_teacher_student_scope
        from apps.ui.card_regions import CardRegion, register_card_region
        from apps.ui.listing import Column, ListColumnAddon, register_list_column
        from apps.ui.navigation import HeaderLink, register_header_link

        from .models import Enrollment, Group
        from .policy import (
            refuse_archiving_enrolled_student,
            teacher_students,
            visible_enrollments,
            visible_groups,
        )
        from .student_card import student_groups_region
        from .student_list import prepare_student_groups, student_groups_text
        from .timeline import register_groups_timeline
        from .views import GroupSection

        register_topic_access(Group._meta.label_lower, record_access(Group, visible_groups))
        register_topic_access(
            Enrollment._meta.label_lower, record_access(Enrollment, visible_enrollments)
        )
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
        from apps.accounts.roles import Role
        from apps.ui.search import SearchProvider, register_search_provider

        from .quick_search import search_contracts, search_groups

        register_search_provider(
            SearchProvider(
                key="groups",
                label=_("Groups"),
                roles=GroupSection.read_roles,
                search=search_groups,
                order=20,
                icon="users-group",
            )
        )
        register_search_provider(
            SearchProvider(
                key="contracts",
                label=_("Contract numbers"),
                roles=(Role.MANAGER, Role.SUPPORTER),  # policy.can_see_contracts
                search=search_contracts,
                order=30,
                icon="clipboard-list",
            )
        )
        register_teacher_student_scope(teacher_students)
        register_archive_guard(refuse_archiving_enrolled_student)
        register_card_region(
            CardRegion(
                key="groups",
                model=Student,
                template_name="groups/student_groups_region.html",
                fragment_id="student-groups",
                build=student_groups_region,
                order=10,
                full_width=True,
            )
        )
        register_list_column(
            ListColumnAddon(
                list_url_name="students:student_list",
                column=Column(
                    label=_("Groups"),
                    value=student_groups_text,
                    template_name="groups/_student_groups_cell.html",
                ),
                position=2,
                prepare=prepare_student_groups,
            )
        )
        register_groups_timeline()
