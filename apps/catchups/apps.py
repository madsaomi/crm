from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class CatchUpsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.catchups"
    verbose_name = _("Catch-ups")

    def ready(self) -> None:
        # Students do not import this app: it plugs into the student card and
        # adds the «Catch-ups» link to the header (administrators, managers and
        # supporters). It also registers its room-occupancy checker with
        # ``groups``, so a group or a booking saved over a future catch-up is
        # refused without ``groups`` ever importing this app, and its mark note
        # with ``attendance``, so the sheet shows «Worked off» without
        # ``attendance`` importing this app.
        from apps.accounts.roles import Role
        from apps.attendance.annotations import register_mark_note
        from apps.groups import occupancy
        from apps.groups.schedule_blocks import register_block_source
        from apps.students.models import Student
        from apps.ui.card_regions import CardRegion, register_card_region
        from apps.ui.home import HomePanel, HomeStat, register_home_panel, register_home_stat
        from apps.ui.navigation import HeaderLink, register_header_link

        from . import realtime
        from .card_regions import student_catchups_region
        from .home import queue_stat, supporter_home_panel
        from .notes import mark_catchup_note
        from .policy import READ_ROLES
        from .services import catchup_clash_messages
        from .timeline import register_catchups_timeline
        from .timetable import catchup_blocks

        occupancy.register_room_occupancy_checker(catchup_clash_messages)
        register_block_source(catchup_blocks)
        register_home_stat(
            HomeStat(
                key="absence-queue",
                label=_("Absences without a catch-up"),
                roles=READ_ROLES,
                value=queue_stat,
                order=30,
            )
        )
        register_home_panel(
            HomePanel(
                key="catchups-today",
                roles=(Role.SUPPORTER,),
                template_name="catchups/home_panel.html",
                build=supporter_home_panel,
                order=20,
            )
        )
        register_mark_note(mark_catchup_note)
        realtime.register()

        register_header_link(
            HeaderLink(
                key="catchups",
                label=_("Absence queue"),
                url_name="catchups:queue",
                roles=READ_ROLES,
                nav_key="queue",
                order=40,
                icon="rotate-clockwise",
            )
        )
        register_header_link(
            HeaderLink(
                key="catchups",
                label=_("Catch-ups"),
                url_name="catchups:catchup_list",
                roles=READ_ROLES,
                nav_key="list",
                order=41,
                icon="list-check",
            )
        )
        register_card_region(
            CardRegion(
                key="catchups",
                model=Student,
                template_name="catchups/student_catchups_region.html",
                fragment_id="student-catchups",
                build=student_catchups_region,
                order=35,
            )
        )
        register_catchups_timeline()
