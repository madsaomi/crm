"""URLs of the schedule's own screens.

Room bookings are stored by ``apps.groups``, which does not import this app,
so ``RoomBooking`` has no ``get_absolute_url``: the schedule app, which owns
the booking screens, builds their links here.
"""

from __future__ import annotations

from django.urls import reverse

from apps.groups.models import RoomBooking


def booking_url(booking: RoomBooking) -> str:
    """The booking's card."""
    return reverse("schedule:booking_detail", args=[booking.pk])
