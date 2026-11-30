"""Forms of the attendance screens: open a month, mark a cell, move a lesson.

Field names are the names of the model fields they fill, so a service's
``ValidationError`` keyed by a model field lands next to the right input.
"""

from __future__ import annotations

from django import forms
from django.utils.translation import gettext_lazy as _

from apps.ui.forms import StyledFormMixin

from .models import AttendanceStatus
from .months import validate_supported

MONTH_FORMAT = "%Y-%m"
# The mark value that removes a mark (``set_attendance(status=None)``).
CLEAR = "clear"


class MonthField(forms.DateField):
    """A month as ``YYYY-MM``; cleans to the first day of that month."""

    default_validators = [validate_supported]

    def __init__(self, **kwargs) -> None:
        kwargs.setdefault("input_formats", [MONTH_FORMAT])
        super().__init__(**kwargs)


class OpenMonthForm(forms.Form):
    billing_month = MonthField(label=_("Month"))


class SheetMonthForm(forms.Form):
    """The month shown on the sheet (``?month=YYYY-MM``)."""

    month = MonthField(label=_("Month"))


class MarkAttendanceForm(forms.Form):
    """One cell of the sheet. The view looks the lesson and enrollment up
    inside the group, so an id of another group is a 404, a malformed one a 400."""

    lesson = forms.IntegerField(min_value=1)
    enrollment = forms.IntegerField(min_value=1)
    status = forms.ChoiceField(choices=[*AttendanceStatus.choices, (CLEAR, _("Clear"))])

    def status_or_none(self) -> AttendanceStatus | None:
        value = self.cleaned_data["status"]
        return None if value == CLEAR else AttendanceStatus(value)


class RescheduleLessonForm(StyledFormMixin, forms.Form):
    rescheduled_to_date = forms.DateField(
        label=_("New date"),
        validators=[validate_supported],
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )
    rescheduled_to_time = forms.TimeField(
        label=_("New time"),
        required=False,
        widget=forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
        help_text=_("Leave empty to keep the group's regular time."),
    )
