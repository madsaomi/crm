"""What other apps put on the home page, registered from ``AppConfig.ready()``.

The home page (``apps.dashboard``) shows data of apps it would otherwise have
to import, and a lower app (attendance, billing) must not import it either.
So, like card regions, each app registers:

* a **stat** — one number with a link (``HomeStat``): «Debts: 2 450 000 сум»;
* a **panel** — a block with its own template (``HomePanel``): «Lessons today».

Each says which roles see it. ``value(user, today)`` / ``build(user, today)``
return ``None`` to leave the stat or panel out for this user (nothing to say).
``apps.ui`` itself knows no stat or panel.
"""

from __future__ import annotations

import datetime
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from django.utils.functional import Promise

from apps.accounts.roles import Role, can_act_as


@dataclass(frozen=True)
class StatValue:
    value: str
    url: str
    note: str = ""
    alert: bool = False  # draws attention (debts, a long queue)


@dataclass(frozen=True, kw_only=True)
class HomeStat:
    key: str
    label: str | Promise
    roles: tuple[Role, ...]
    value: Callable[[Any, datetime.date], StatValue | None]
    order: int = 100


@dataclass(frozen=True, kw_only=True)
class HomePanel:
    key: str
    roles: tuple[Role, ...]
    template_name: str
    # (user, today, request) -> template context, or None to leave the panel out.
    build: Callable[[Any, datetime.date, Any], Mapping[str, Any] | None]
    order: int = 100
    wide: bool = False  # the whole width of the page; the others sit two in a row


@dataclass(frozen=True)
class ShownStat:
    label: str | Promise
    value: StatValue


@dataclass(frozen=True)
class ShownPanel:
    template_name: str
    context: Mapping[str, Any]
    wide: bool = False


_stats: dict[str, HomeStat] = {}
_panels: dict[str, HomePanel] = {}


def register_home_stat(stat: HomeStat) -> None:
    """Add or replace (by ``key``) a home stat; safe to call more than once."""
    _stats[stat.key] = stat


def register_home_panel(panel: HomePanel) -> None:
    """Add or replace (by ``key``) a home panel; safe to call more than once."""
    _panels[panel.key] = panel


def stats_for(user, today: datetime.date) -> list[ShownStat]:
    shown = []
    for stat in sorted(_stats.values(), key=lambda s: (s.order, s.key)):
        if can_act_as(user, *stat.roles) and (value := stat.value(user, today)) is not None:
            shown.append(ShownStat(stat.label, value))
    return shown


def panels_for(user, today: datetime.date, request=None) -> list[ShownPanel]:
    shown = []
    for panel in sorted(_panels.values(), key=lambda p: (p.order, p.key)):
        if (
            can_act_as(user, *panel.roles)
            and (context := panel.build(user, today, request)) is not None
        ):
            shown.append(ShownPanel(panel.template_name, context, wide=panel.wide))
    return shown
