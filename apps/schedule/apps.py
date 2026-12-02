from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class ScheduleConfig(AppConfig):
    """The schedule grid and the room-booking screens. Presentation only: the
    booking model and its rules live in ``apps.groups``; nothing imports this app."""

    name = "apps.schedule"
    verbose_name = _("Schedule")

    def ready(self) -> None:
        from apps.realtime.topics import register_topic_access
        from apps.ui.navigation import HeaderLink, register_header_link

        from .views import SCHEDULE_TOPIC, BookingSection, GridSection, schedule_topic_access

        register_topic_access(SCHEDULE_TOPIC, schedule_topic_access)
        register_header_link(
            HeaderLink(
                key=GridSection.section_key,
                label=_("Schedule"),
                url_name="schedule:grid",
                roles=GridSection.read_roles,
                nav_key=GridSection.nav_key,
                order=30,
                icon="calendar-week",
            )
        )
        register_header_link(
            HeaderLink(
                key=BookingSection.section_key,
                label=_("Room bookings"),
                url_name="schedule:booking_list",
                roles=BookingSection.read_roles,
                nav_key=BookingSection.nav_key,
                order=31,
                icon="calendar-event",
            )
        )
