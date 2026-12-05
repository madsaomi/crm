"""Blocks of the schedule grid: the shared base and the registry of sources.

The schedule grid (``apps.schedule``) is presentation only and nobody imports
it. Apps that add their own blocks to it (catch-ups) still need the same
protocol, so it lives here, in ``groups``: both depend on this app, and neither
imports the other's screens.
"""

from __future__ import annotations

import datetime
from collections.abc import Callable
from dataclasses import dataclass
from typing import ClassVar

from django.contrib.auth.base_user import AbstractBaseUser


@dataclass(frozen=True)
class ScheduleWindow:
    """What a block source is asked for: the branch and the days shown."""

    branch_id: int | None
    dates: tuple[datetime.date, ...]
    several_days: bool  # a set of days is shown, so each block names its date


@dataclass(frozen=True, kw_only=True)
class Block:
    """Where a block sits: a room, from ``start`` to ``end`` minutes after midnight."""

    kind: ClassVar[str]
    template_name: ClassVar[str | None] = None
    room_id: int
    start: int
    end: int
    time_label: str


BlockSource = Callable[[ScheduleWindow, AbstractBaseUser], list[Block]]

_block_sources: list[BlockSource] = []


def register_block_source(source: BlockSource) -> None:
    """Add a source of blocks for the selected branch and dates."""
    if source not in _block_sources:
        _block_sources.append(source)


def block_sources() -> tuple[BlockSource, ...]:
    """The registered sources, in registration order."""
    return tuple(_block_sources)
