"""Extension points for annotating attendance marks on the sheet.

``attendance`` does not import ``catchups``: an app that knows a mark was made
up (a catch-up with status «done», task 10) registers a note function here,
and the sheet asks every registered function once per sheet. One call serves
the whole sheet with one query per registered function, so the number of
queries does not grow with the number of marks (Q-21).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

# A function that maps attendance mark ids to a note shown in the cell.
MarkNote = Callable[[Iterable[int]], dict[int, str]]

_mark_note_functions: list[MarkNote] = []


def register_mark_note(fn: MarkNote) -> None:
    """Register a function that annotates marks; called once from the other
    app's ``AppConfig.ready()``."""
    _mark_note_functions.append(fn)


def mark_notes(mark_ids: Iterable[int]) -> dict[int, str]:
    """The notes for the given attendance mark ids, from every registered
    function (``{}`` when there are no ids or no functions)."""
    ids = list(mark_ids)
    if not ids:
        return {}
    notes: dict[int, str] = {}
    for fn in _mark_note_functions:
        notes.update(fn(ids))
    return notes
