from django.utils.translation import gettext_lazy as _

from apps.ui.listing import Column, ListFilter
from apps.ui.views import ArchivableListView, ScreenMixin

from .choices import branch_choices, direction_choices
from .models import Branch, Direction, Level, Room, Textbook

# Project-level template: the "Reference data" sidebar also lists staff.
REFERENCES_TABS = "components/references_tabs.html"


class ReferenceSection(ScreenMixin):
    """Shared by every screen of the "Reference data" section."""

    section_key = "references"
    section_tabs = REFERENCES_TABS


class ReferenceListView(ReferenceSection, ArchivableListView):
    pass


class BranchListView(ReferenceListView):
    model = Branch
    url_prefix = "catalog:branch"
    nav_key = "branches"
    search_fields = ("name", "address")
    columns = (
        Column(label=_("Name"), value="name"),
        Column(label=_("Address"), value="address"),
    )
    empty_text = _("No branches yet.")


class RoomListView(ReferenceListView):
    model = Room
    url_prefix = "catalog:room"
    nav_key = "rooms"
    search_fields = ("name",)
    select_related = ("branch",)
    filters = (
        ListFilter(param="branch", label=_("Branch"), lookup="branch", choices=branch_choices),
    )
    columns = (
        Column(label=_("Name"), value="name"),
        Column(label=_("Branch"), value="branch"),
        Column(label=_("Capacity"), value="capacity", numeric=True),
    )
    empty_text = _("No rooms yet.")


class DirectionListView(ReferenceListView):
    model = Direction
    url_prefix = "catalog:direction"
    nav_key = "directions"
    search_fields = ("name",)
    columns = (Column(label=_("Name"), value="name"),)
    empty_text = _("No directions yet.")


_DIRECTION_FILTER = ListFilter(
    param="direction", label=_("Direction"), lookup="direction", choices=direction_choices
)


class LevelListView(ReferenceListView):
    model = Level
    url_prefix = "catalog:level"
    nav_key = "levels"
    search_fields = ("name",)
    select_related = ("direction",)
    filters = (_DIRECTION_FILTER,)
    columns = (
        Column(label=_("Name"), value="name"),
        Column(label=_("Direction"), value="direction"),
        Column(label=_("Order"), value="order", numeric=True),
    )
    empty_text = _("No levels yet.")


class TextbookListView(ReferenceListView):
    model = Textbook
    url_prefix = "catalog:textbook"
    nav_key = "textbooks"
    search_fields = ("name",)
    select_related = ("direction",)
    filters = (_DIRECTION_FILTER,)
    columns = (
        Column(label=_("Name"), value="name"),
        Column(
            label=_("Direction"), value=lambda book: book.direction or "—", sort="direction__name"
        ),
    )
    empty_text = _("No textbooks yet.")
