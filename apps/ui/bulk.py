"""Shared row selection and extensions contributed by other applications."""

from collections.abc import Callable

from django.contrib.auth.base_user import AbstractBaseUser

from .listing import BulkAction

MAX_ROW_ID = 2**63 - 1

BulkActions = Callable[[AbstractBaseUser], tuple[BulkAction, ...]]
_providers: dict[str, BulkActions] = {}


def register_bulk_actions(list_url_name: str, provider: BulkActions) -> None:
    _providers[list_url_name] = provider


def bulk_actions_for(list_url_name: str, user: AbstractBaseUser) -> tuple[BulkAction, ...]:
    provider = _providers.get(list_url_name)
    return provider(user) if provider else ()


def parse_selected_ids(raw: str, *, limit: int) -> set[int] | None:
    if not raw or len(raw) > limit * 20 - 1:
        return None
    parts = raw.split(",")
    if len(parts) > limit or any(
        len(part) > 19 or not part.isascii() or not part.isdecimal() for part in parts
    ):
        return None
    ids = {int(part) for part in parts}
    return ids if min(ids) > 0 and max(ids) <= MAX_ROW_ID else None
