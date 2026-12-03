"""Columns other apps add to the group card's list of students.

``apps.groups`` owns the list (``enrollment_table``); an app that knows more
about each enrolled student — billing knows this month's sum and the
balance — registers a ``RosterColumn`` from ``AppConfig.ready()``. A column
decides itself whether the reader may see it (``values`` returns ``None``
to leave the column out) and reads its values for all rows at once.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from django.utils.functional import Promise


@dataclass(frozen=True)
class RosterValue:
    text: str
    alert: bool = False  # shown in the danger colour (a debt)


@dataclass(frozen=True, kw_only=True)
class RosterColumn:
    key: str
    label: str | Promise
    #: ``values(group, enrollments, user)`` -> ``{enrollment pk: RosterValue}``,
    #: or ``None`` when ``user`` may not see the column.
    #: For a student roster, ``group`` is None and the rows can span groups.
    values: Callable[[Any, Sequence[Any], Any], dict[int, RosterValue] | None]
    numeric: bool = True
    order: int = 100
    on_student_card: bool = False


_columns: dict[str, RosterColumn] = {}


def register_roster_column(column: RosterColumn) -> None:
    """Add or replace (by ``key``) a column; safe to call more than once."""
    _columns[column.key] = column


def roster_columns_for(
    group, enrollments: Sequence[Any], user
) -> list[tuple[RosterColumn, dict[int, RosterValue]]]:
    """The registered columns ``user`` may see, in order, with their values."""
    shown = []
    for column in sorted(_columns.values(), key=lambda c: (c.order, c.key)):
        if group is None and not column.on_student_card:
            continue
        values = column.values(group, enrollments, user)
        if values is not None:
            shown.append((column, values))
    return shown
