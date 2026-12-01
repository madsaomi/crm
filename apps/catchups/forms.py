"""Forms of the catch-up screens. Field names are the model fields they fill,
so a service's ``ValidationError`` keyed by a model field lands next to the
right input."""

from __future__ import annotations

from django import forms
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import User
from apps.accounts.roles import Role
from apps.attendance.models import Attendance
from apps.catalog.models import Room
from apps.groups.forms import StudentChoiceField
from apps.students.models import Student
from apps.ui.forms import StyledFormMixin

from .models import CatchUp


def active_supporters():
    """Supporters who may be picked now (inactive staff are kept out)."""
    return User.objects.filter(role=Role.SUPPORTER, is_active=True).order_by(
        "first_name", "last_name", "username"
    )


class MissedChoiceField(forms.ModelMultipleChoiceField):
    def label_from_instance(self, mark: Attendance) -> str:
        return f"{mark.lesson.date:%d.%m.%Y} · {mark.get_status_display()}"


class CatchUpForm(StyledFormMixin, forms.ModelForm):
    """A catch-up: student (searchable), the absences it makes up for, the
    time, the room and the supporter. The view hands in ``students`` (narrowed
    by the search box) and ``absences`` (the chosen student's own absences), so
    the checkboxes never list another student's marks."""

    student = StudentChoiceField(label=_("Student"), queryset=Student.objects.none())
    missed = MissedChoiceField(
        label=_("Missed lessons"),
        queryset=Attendance.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text=_("Leave empty for a student falling behind; then explain why."),
    )

    class Meta:
        model = CatchUp
        fields = (
            "student",
            "missed",
            "date",
            "start_time",
            "duration_minutes",
            "room",
            "supporter",
            "reason",
            "note",
        )
        widgets = {
            "date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "start_time": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
            "reason": forms.Textarea(attrs={"rows": 2}),
            "note": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, students, absences, student_select_url="", **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["student"].queryset = students
        self.fields["missed"].queryset = absences.select_related("lesson")
        self.fields["room"].queryset = Room.objects.select_related("branch")
        self.fields["supporter"].queryset = active_supporters()
        if student_select_url:
            self.fields["student"].widget.attrs.update(
                {
                    "data-select-url": student_select_url,
                    "onchange": (
                        "var u=this.dataset.selectUrl;"
                        "if(this.value)location.href=u+(u.indexOf('?')===-1?'?':'&')"
                        "+'student='+this.value;"
                    ),
                }
            )


class CatchUpUpdateForm(StyledFormMixin, forms.ModelForm):
    """Editing a planned catch-up: only its slot may move (date, time, room,
    supporter); the student and the missed marks stay as they are."""

    class Meta:
        model = CatchUp
        fields = (
            "date",
            "start_time",
            "duration_minutes",
            "room",
            "supporter",
            "reason",
            "note",
        )
        widgets = {
            "date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "start_time": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
            "reason": forms.Textarea(attrs={"rows": 2}),
            "note": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["room"].queryset = Room.objects.select_related("branch")
        self.fields["supporter"].queryset = active_supporters()


class CancelForm(StyledFormMixin, forms.Form):
    """Cancelling a catch-up: the reason is required."""

    cancel_reason = forms.CharField(label=_("Reason"), max_length=200)
