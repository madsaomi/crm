from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class AttendanceConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.attendance"
    verbose_name = _("Attendance")

    def ready(self) -> None:
        from apps.groups.models import Group
        from apps.students.models import Student
        from apps.ui.card_regions import CardRegion, register_card_region

        from .card_regions import group_attendance_region, student_attendance_region
        from .realtime import register

        register()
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
