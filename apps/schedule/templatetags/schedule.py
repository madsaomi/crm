"""Template helpers of the schedule grid."""

from __future__ import annotations

from django import template
from django.urls import reverse
from django.utils.http import urlencode

from apps.schedule.grid import SLOT_MINUTES, minute_label

register = template.Library()


@register.simple_tag
def booking_cell_url(date, cell, grid) -> str:
    """The booking form for an empty grid cell: its date, room and half hour."""
    start = grid.time_range.start + cell.first_slot * SLOT_MINUTES
    end = start + SLOT_MINUTES
    query = urlencode(
        {
            "date": date.isoformat(),
            "room": cell.lane,
            "start": minute_label(start),
            "end": minute_label(end),
        }
    )
    return f"{reverse('schedule:booking_create')}?{query}"
