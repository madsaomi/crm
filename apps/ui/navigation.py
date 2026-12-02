"""The app menu (the left sidebar), filled by the apps that own the sections.

Each app registers its links in ``AppConfig.ready()`` with the roles that may
open the target screen (normally the section's ``read_roles``), so the menu
never offers a link the screen would refuse. ``apps.ui`` knows no section:
only the few groups the menu is split into.

A section with several pages (debtors and payments, the grid and the room
bookings) registers one link per page, each with the page's ``nav_key``; a
link with no ``nav_key`` stands for every page of its section.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _

from apps.accounts.roles import Role, can_act_as


@dataclass(frozen=True)
class NavGroup:
    """A heading of the menu; ``label`` empty means no heading (the home link)."""

    key: str
    label: str | Promise
    order: int


HOME = NavGroup("home", "", 0)
STUDY = NavGroup("study", _("Teaching"), 10)
PEOPLE = NavGroup("people", _("Students and intake"), 20)
MONEY = NavGroup("money", _("Finance"), 30)
ADMIN = NavGroup("admin", _("Administration"), 40)


@dataclass(frozen=True, kw_only=True)
class HeaderLink:
    """A menu link.

    ``key`` matches the ``section_key`` of the section's screens and
    ``nav_key`` (optional) the ``nav_key`` of one page of it: together they
    mark the link current. ``icon`` names a Tabler icon from ``static/icons/``.
    """

    key: str
    label: str | Promise
    url_name: str
    roles: tuple[Role, ...]
    group: NavGroup = field(default=STUDY)
    nav_key: str = ""
    order: int = 100
    icon: str = ""

    def is_current(self, section_key: str, nav_key: str) -> bool:
        return self.key == section_key and (not self.nav_key or self.nav_key == nav_key)


@dataclass(frozen=True)
class NavSection:
    """One group of the menu with the links a user may follow."""

    group: NavGroup
    links: tuple[HeaderLink, ...]


_registry: dict[tuple[str, str], HeaderLink] = {}


def register_header_link(link: HeaderLink) -> None:
    """Add or replace (by ``key`` and ``nav_key``) a menu link; safe to call twice."""
    _registry[(link.key, link.nav_key)] = link


def header_links_for(user) -> list[HeaderLink]:
    """The registered links ``user`` may follow, in display order."""
    links = sorted(
        _registry.values(), key=lambda link: (link.group.order, link.order, link.key, link.nav_key)
    )
    return [link for link in links if can_act_as(user, *link.roles)]


def nav_sections_for(user) -> list[NavSection]:
    """The menu for ``user``: groups in order, each with its links; empty groups left out."""
    sections: list[NavSection] = []
    for link in header_links_for(user):
        if sections and sections[-1].group == link.group:
            sections[-1] = NavSection(link.group, (*sections[-1].links, link))
        else:
            sections.append(NavSection(link.group, (link,)))
    return sections
