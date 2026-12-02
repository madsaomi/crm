from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class CatalogConfig(AppConfig):
    name = "apps.catalog"
    verbose_name = _("Reference data")

    def ready(self) -> None:
        from apps.ui.navigation import ADMIN, HeaderLink, register_header_link

        from . import signals  # noqa: F401  (registers the staff-assignment guard)
        from .views import BranchListView, ReferenceSection

        register_header_link(
            HeaderLink(
                key=ReferenceSection.section_key,
                label=_("Reference data"),
                url_name="catalog:branch_list",
                roles=BranchListView.read_roles,  # the screen the link opens
                group=ADMIN,
                order=10,
                icon="books",
            )
        )
