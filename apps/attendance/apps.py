from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class AttendanceConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.attendance"
    verbose_name = _("Attendance")

    def ready(self) -> None:
        from apps.accounts.roles import Role
        from apps.groups.models import Group
        from apps.students.models import Student
        from apps.ui.card_regions import CardRegion, register_card_region
        from apps.ui.home import HomePanel, register_home_panel
        from apps.ui.navigation import STUDY, HeaderLink, register_header_link

        from .card_regions import group_attendance_region, student_attendance_region
        from .home import teacher_home_panel
        from .policy import ATTENDANCE_REPORT_ROLES
        from .realtime import register
        from .timeline import register_attendance_timeline

        register()
        register_header_link(
            HeaderLink(
                key="attendance_report",
                label=_("Attendance"),
                url_name="attendance:report",
                roles=ATTENDANCE_REPORT_ROLES,
                group=STUDY,
                order=40,
                icon="chart-bar",
            )
        )
        register_home_panel(
            HomePanel(
                key="lessons-today",
                roles=(Role.TEACHER,),
                template_name="attendance/home_panel.html",
                build=teacher_home_panel,
                order=10,
                wide=True,
            )
        )
        register_card_region(
            CardRegion(
                key="attendance",
                model=Group,
                template_name="attendance/group_attendance_region.html",
                build=group_attendance_region,
                order=20,
            )
        )
        register_card_region(
            CardRegion(
                key="attendance",
                model=Student,
                template_name="attendance/student_attendance_region.html",
                build=student_attendance_region,
                order=20,
            )
        )
        register_attendance_timeline()
