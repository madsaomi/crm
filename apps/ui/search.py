"""The quick search (Ctrl+K): providers registered by the apps that own the data.

The search box in the menu asks every registered provider the user may use
(``roles``) for a few hits. A provider scopes its rows the way its own list
does (a teacher finds only their students and groups; phones and contract
numbers only for who may see them), so the search never shows more than the
screens would. Menu links matching the words are added by ``apps.ui`` itself.

    register_search_provider(
        SearchProvider(key="students", label=_("Students"), roles=..., search=search_students)
    )

``search(user, term, limit)`` returns at most ``limit`` ``SearchHit`` s in
one or two queries, whatever the number of rows.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _

from apps.accounts.roles import Role, can_act_as, can_handle_contracts

MIN_TERM_LENGTH = 2
HITS_PER_PROVIDER = 5


@dataclass(frozen=True)
class SearchHit:
    title: str
    url: str
    subtitle: str = ""


@dataclass(frozen=True, kw_only=True)
class SearchProvider:
    key: str
    label: str | Promise
    roles: tuple[Role, ...]
    search: Callable[[object, str, int], list[SearchHit]]
    order: int = 100
    icon: str = ""


@dataclass(frozen=True)
class SearchGroup:
    label: str | Promise
    icon: str
    hits: tuple[SearchHit, ...]


_providers: dict[str, SearchProvider] = {}


def register_search_provider(provider: SearchProvider) -> None:
    """Add or replace (by ``key``) a search provider; safe to call more than once."""
    _providers[provider.key] = provider


def clean_term(raw: str) -> str:
    """The words to look for: trimmed, inner spaces collapsed, at most 100 characters."""
    return " ".join((raw or "").split())[:100]


def search_all(user, term: str) -> list[SearchGroup]:
    """Hits of every provider ``user`` may use, in provider order; empty groups left out."""
    term = clean_term(term)
    if len(term) < MIN_TERM_LENGTH:
        return []
    groups = []
    for provider in sorted(_providers.values(), key=lambda p: (p.order, p.key)):
        if not can_act_as(user, *provider.roles):
            continue
        hits = provider.search(user, term, HITS_PER_PROVIDER)
        if hits:
            groups.append(SearchGroup(provider.label, provider.icon, tuple(hits)))
    return groups


def search_texts(user) -> dict[str, str | Promise]:
    """The quick search's placeholder and hint, naming only what this user can
    find: no phones for teachers, no contract numbers but for administrators
    and managers (SPEC §4, the same gates as students and contracts policy)."""
    if can_handle_contracts(user):
        return {
            "search_placeholder": _("Student, phone, group, contract number…"),
            "search_hint": _(
                "Type a student's name or phone, a group, a contract number or a section."
            ),
        }
    if can_act_as(user, Role.MANAGER, Role.SUPPORTER):
        return {
            "search_placeholder": _("Student, phone, group…"),
            "search_hint": _("Type a student's name or phone, a group or a section."),
        }
    return {
        "search_placeholder": _("Student, group…"),
        "search_hint": _("Type a student's name, a group or a section."),
    }
