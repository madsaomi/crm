"""Placement maths of the schedule grid: which cell a block lands in and how
many 30-minute slots it spans. Pure Python, no database, no Django (minutes and overlaps come from
``apps.groups.timespans``, the arithmetic the overlap rules use).

A *lane* is one room. Each placement (a group's lesson, a booking) sits in
one lane from ``start`` to ``end`` minutes after midnight. ``lay_out_lane``
turns a lane's placements into a run of cells covering the whole time range:
an empty cell per free slot, and one cell per cluster of placements whose
slots touch. A cluster holds every placement in it, so two blocks that share
a slot are shown together (stacked), never one hiding the other; a cluster
whose placements really overlap in time is marked as a conflict.

``build_grid`` arranges the lanes in one of two layouts:

* ``Layout.ROOMS_AS_COLUMNS``: a row per slot, a column per room; a cell
  spans rows (``rowspan``);
* ``Layout.TIMES_AS_COLUMNS``: a row per room, a column per slot; a cell
  spans columns (``colspan``).

In the first layout a row lists only the cells that *start* in it: the ones
started higher up still cover it through their ``rowspan``, as an HTML
table expects.
"""

from __future__ import annotations

from collections.abc import Hashable, Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from apps.groups.timespans import MINUTES_PER_DAY, spans_overlap

SLOT_MINUTES = 30


class Layout(StrEnum):
    ROOMS_AS_COLUMNS = "rooms"
    TIMES_AS_COLUMNS = "times"


@dataclass(frozen=True)
class TimeRange:
    """Minutes after midnight, ``start`` inclusive, ``end`` exclusive, on slot boundaries."""

    start: int
    end: int

    def __post_init__(self) -> None:
        if not (0 <= self.start < self.end <= MINUTES_PER_DAY):
            raise ValueError(f"Bad time range {self.start}..{self.end}.")
        if self.start % SLOT_MINUTES or self.end % SLOT_MINUTES:
            raise ValueError("A time range must start and end on a slot boundary.")

    @classmethod
    def covering(cls, spans: Iterable[tuple[int, int]], *, default: TimeRange) -> TimeRange:
        """The working day ``default`` widened to the earliest start and the
        latest end of ``spans``, on whole slots.

        The grid always shows the centre's hours (08:30–20:30) even on a quiet
        day, and a lesson or booking outside them stays visible instead of
        being cut off.
        """
        spans = list(spans)
        if not spans:
            return default
        start = min(default.start, min(start for start, _ in spans))
        end = max(default.end, max(end for _, end in spans))
        return cls(_floor_to_slot(start), min(_ceil_to_slot(end), MINUTES_PER_DAY))

    @property
    def slot_count(self) -> int:
        return (self.end - self.start) // SLOT_MINUTES

    @property
    def slot_starts(self) -> list[int]:
        return list(range(self.start, self.end, SLOT_MINUTES))

    def slot_of(self, minute: int) -> int:
        """Index of the slot holding ``minute`` (clamped into the range)."""
        minute = min(max(minute, self.start), self.end - 1)
        return (minute - self.start) // SLOT_MINUTES

    def slots_between(self, start: int, end: int) -> tuple[int, int]:
        """First slot index and number of slots a span ``[start, end)`` touches."""
        first = self.slot_of(start)
        last = self.slot_of(max(end - 1, start))
        return first, last - first + 1


DEFAULT_DAY = TimeRange(8 * 60 + 30, 20 * 60 + 30)


@dataclass(frozen=True)
class Placement:
    """``item`` in ``lane`` from ``start`` to ``end`` minutes after midnight."""

    lane: Hashable
    start: int
    end: int
    item: Any


@dataclass(frozen=True)
class Cell:
    """``span`` slots from slot ``first_slot``; empty when it holds no items.

    ``lane`` is the cell's room key, so a screen can link an empty cell to a
    booking for that room; ``None`` when the cell was laid out on its own.
    """

    first_slot: int
    span: int
    items: tuple[Any, ...] = ()
    has_conflict: bool = False
    lane: Hashable | None = None

    @property
    def is_empty(self) -> bool:
        return not self.items


@dataclass(frozen=True)
class GridRow:
    heading: Any
    cells: list[Cell] = field(default_factory=list)


@dataclass(frozen=True)
class Grid:
    """Rows of cells ready for a ``<table>``; ``spans_rows`` says whether a
    cell's span is a ``rowspan`` (else a ``colspan``)."""

    layout: Layout
    column_headings: list[Any]
    rows: list[GridRow]
    time_range: TimeRange

    @property
    def spans_rows(self) -> bool:
        return self.layout is Layout.ROOMS_AS_COLUMNS


def minute_label(minute: int) -> str:
    """``540`` → ``"09:00"``."""
    return f"{minute // 60:02d}:{minute % 60:02d}"


def lay_out_lane(
    placements: Iterable[Placement], time_range: TimeRange, *, lane: Hashable | None = None
) -> list[Cell]:
    """Cells covering every slot of ``time_range``, in order (see the module doc)."""
    clusters = _clusters(sorted(placements, key=lambda p: (p.start, p.end)), time_range)
    cells: list[Cell] = []
    next_free = 0
    for first, span, members in clusters:
        cells.extend(Cell(first_slot=slot, span=1, lane=lane) for slot in range(next_free, first))
        cells.append(
            Cell(
                first_slot=first,
                span=span,
                items=tuple(p.item for p in members),
                has_conflict=_any_overlap(members),
                lane=lane,
            )
        )
        next_free = first + span
    cells.extend(
        Cell(first_slot=slot, span=1, lane=lane) for slot in range(next_free, time_range.slot_count)
    )
    return cells


def build_grid(
    lanes: Sequence[tuple[Hashable, Any]],
    placements: Iterable[Placement],
    time_range: TimeRange,
    layout: Layout,
) -> Grid:
    """The grid of ``lanes`` (``(key, heading)`` in display order) in ``layout``.

    Placements whose lane is not among ``lanes`` are left out.
    """
    by_lane: dict[Hashable, list[Placement]] = {key: [] for key, _ in lanes}
    for placement in placements:
        if placement.lane in by_lane:
            by_lane[placement.lane].append(placement)
    lane_cells = [
        (heading, lay_out_lane(by_lane[key], time_range, lane=key)) for key, heading in lanes
    ]
    time_headings = [minute_label(minute) for minute in time_range.slot_starts]
    if layout is Layout.TIMES_AS_COLUMNS:
        rows = [GridRow(heading=heading, cells=cells) for heading, cells in lane_cells]
        return Grid(layout=layout, column_headings=time_headings, rows=rows, time_range=time_range)
    rows = [
        GridRow(
            heading=time_headings[slot],
            cells=[cell for _, cells in lane_cells for cell in cells if cell.first_slot == slot],
        )
        for slot in range(time_range.slot_count)
    ]
    return Grid(
        layout=layout,
        column_headings=[heading for _, heading in lanes],
        rows=rows,
        time_range=time_range,
    )


# --- helpers ---------------------------------------------------------------


def _floor_to_slot(minute: int) -> int:
    return minute // SLOT_MINUTES * SLOT_MINUTES


def _ceil_to_slot(minute: int) -> int:
    return -(-minute // SLOT_MINUTES) * SLOT_MINUTES


def _clusters(
    placements: list[Placement], time_range: TimeRange
) -> list[tuple[int, int, list[Placement]]]:
    """Placements (sorted by start) grouped while their slots touch:
    ``(first slot, span, members)`` in order."""
    clusters: list[tuple[int, int, list[Placement]]] = []
    for placement in placements:
        first, span = time_range.slots_between(placement.start, placement.end)
        if clusters and first < clusters[-1][0] + clusters[-1][1]:
            c_first, c_span, members = clusters[-1]
            end = max(c_first + c_span, first + span)
            clusters[-1] = (c_first, end - c_first, [*members, placement])
        else:
            clusters.append((first, span, [placement]))
    return clusters


def _any_overlap(members: Sequence[Placement]) -> bool:
    return any(
        spans_overlap(a.start, a.end, b.start, b.end)
        for index, a in enumerate(members)
        for b in members[index + 1 :]
    )
