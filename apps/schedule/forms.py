from __future__ import annotations

from django import forms
from django.utils.translation import gettext_lazy as _

from apps.catalog.models import Room
from apps.groups.models import RoomBooking
from apps.ui.forms import StyledFormMixin, selectable

DATE_INPUT_FORMATS = ["%Y-%m-%d", "%d.%m.%Y"]


class RoomBookingForm(StyledFormMixin, forms.ModelForm):
    """Room, date, times and reason; who booked it is set by ``services.save_booking``.

    The model's ``clean()`` checks overlaps with groups and other bookings;
    the service checks them again with the room locked.
    """

    fieldsets = [(_("Place and time"), ["room", "date", "start_time", "end_time", "reason"])]
    wide_fields = ("reason",)

    class Meta:
        model = RoomBooking
        fields = ["room", "date", "start_time", "end_time", "reason"]
        widgets = {
            "date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "start_time": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
            "end_time": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
        }

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["date"].input_formats = DATE_INPUT_FORMATS
        self.fields["room"].queryset = selectable(
            Room.objects.select_related("branch"), [self.instance.room_id]
        )
