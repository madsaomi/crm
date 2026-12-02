from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class WaitlistConfig(AppConfig):
    name = "apps.waitlist"
    verbose_name = _("Applications")

    def ready(self) -> None:
        # Students, groups and the header do not import this app: it plugs
        # into them (a card region, a header link, an enrollment listener).
        from apps.groups.events import register_enrollment_listener
        from apps.students.models import Student
        from apps.ui.card_regions import CardRegion, register_card_region
        from apps.ui.home import HomeStat, register_home_stat
        from apps.ui.navigation import PEOPLE, HeaderLink, register_header_link
        from apps.ui.search import SearchProvider, register_search_provider

        from . import realtime
        from .card_regions import student_applications_region
        from .home import active_applications_stat
        from .hooks import mark_application_enrolled
        from .quick_search import search_applications
        from .timeline import register_waitlist_timeline
        from .views import ApplicationSection

        register_search_provider(
            SearchProvider(
                key="applications",
                label=_("Applications"),
                roles=ApplicationSection.read_roles,
                search=search_applications,
                order=40,
                icon="clipboard-list",
            )
        )

        register_home_stat(
            HomeStat(
                key="applications",
                label=_("Applications in work"),
                roles=ApplicationSection.read_roles,
                value=active_applications_stat,
                order=20,
            )
        )

        register_header_link(
            HeaderLink(
                key=ApplicationSection.section_key,
                label=_("Applications"),
                url_name="waitlist:application_list",
                roles=ApplicationSection.read_roles,
                group=PEOPLE,
                order=25,
                icon="clipboard-list",
            )
        )
        register_card_region(
            CardRegion(
                key="applications",
                model=Student,
                template_name="waitlist/student_applications_region.html",
                build=student_applications_region,
                order=15,
            )
        )
        register_enrollment_listener(mark_application_enrolled)
        register_waitlist_timeline()
        realtime.register()
