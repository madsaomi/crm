"""Forms for opening a month and rescheduling a lesson."""

from __future__ import annotations

from django import forms
from django.utils.translation import gettext_lazy as _

from apps.ui.forms import StyledFormMixin


class RescheduleLessonForm(StyledFormMixin, forms.Form):
    to_date = forms.DateField(
        label=_("New date"),
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )
    to_time = forms.TimeField(
        label=_("New time"),
        required=False,
        widget=forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
        help_text=_("Leave empty to keep the group's regular time."),
    )
