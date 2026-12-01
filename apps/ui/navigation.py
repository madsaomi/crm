"""Top-level header links, registered by the apps that own the sections.

Each app registers its link in ``AppConfig.ready()`` with the roles that may
open the section (normally the section's ``read_roles``), so the header never
offers a link the target screen would refuse. ``apps.ui`` itself knows no
section.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.utils.functional import Promise

from apps.accounts.roles import Role, can_act_as


@dataclass(frozen=True, kw_only=True)
class HeaderLink:
    """``key`` matches the ``section_key`` of the section's screens (marks it current);
    ``icon`` names a Tabler icon from ``static/icons/`` (``{% icon %}``), shown before the label."""

    key: str
    label: str | Promise
    url_name: str
    roles: tuple[Role, ...]
    order: int = 100
    icon: str = ""


_registry: dict[str, HeaderLink] = {}


def register_header_link(link: HeaderLink) -> None:
    """Add or replace (by ``key``) a header link; safe to call more than once."""
    _registry[link.key] = link


def header_links_for(user) -> list[HeaderLink]:
    """The registered links ``user`` may follow, in display order."""
    links = sorted(_registry.values(), key=lambda link: (link.order, link.key))
    return [link for link in links if can_act_as(user, *link.roles)]
