from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class ScheduleConfig(AppConfig):
    """The schedule grid and the room-booking screens. Presentation only: the
    booking model and its rules live in ``apps.groups``; nothing imports this app."""

    name = "apps.schedule"
    verbose_name = _("Schedule")

    def ready(self) -> None:
        from apps.ui.navigation import HeaderLink, register_header_link

        from .views import GridSection

        register_header_link(
            HeaderLink(
                key=GridSection.section_key,
                label=_("Schedule"),
                url_name="schedule:grid",
                roles=GridSection.read_roles,
                order=30,
                icon="calendar-week",
            )
        )
