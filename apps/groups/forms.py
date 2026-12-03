from __future__ import annotations

from django import forms
from django.db.models import QuerySet
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import User
from apps.accounts.roles import Role
from apps.catalog.models import Direction, Level, Room, Textbook
from apps.students.forms import StudentChoiceField
from apps.students.models import Student
from apps.ui.forms import StyledFormMixin, SumField, selectable

from .models import Group
from .seats import seats_label
from .weekdays import DaysPattern, day_choices, from_mask, pattern_of, to_mask

DATE_INPUT_FORMATS = ["%Y-%m-%d", "%d.%m.%Y"]


def active_staff(role: Role):
    """Staff who may be picked for ``role`` now (the current value is kept by ``selectable``)."""
    return User.objects.filter(role=role, is_active=True).order_by("first_name", "last_name")


class GroupForm(StyledFormMixin, forms.ModelForm):
    """The group's fields; days are a quick pick (MWF / TTS) or any set of days.

    ``days_pattern`` and the day checkboxes together give ``weekdays`` (the
    stored mask) in ``clean()``, before the model checks the schedule.
    """

    days_pattern = forms.ChoiceField(
        label=_("Days"), choices=DaysPattern.choices, widget=forms.RadioSelect
    )
    weekdays = forms.TypedMultipleChoiceField(
        label=_("Other days"),
        choices=day_choices,
        coerce=int,
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text=_("Only for “Other days”: tick each day of the week, Sunday included."),
    )
    monthly_price = SumField(label=_("Price per month, UZS"), help_text=_("E.g. 690 000."))

    field_order = [
        "direction",
        "level",
        "textbook",
        "teacher",
        "room",
        "capacity",
        "days_pattern",
        "weekdays",
        "start_time",
        "duration_minutes",
        "start_date",
        "end_date",
        "monthly_price",
        "status",
        "responsible_manager",
        "note",
    ]

    fieldsets = [
        (_("Group"), ["direction", "level", "textbook", "teacher"]),
        (
            _("Place and time"),
            ["room", "capacity", "days_pattern", "weekdays", "start_time", "duration_minutes"],
        ),
        (
            _("Course and price"),
            ["start_date", "end_date", "monthly_price", "status", "responsible_manager"],
        ),
        (_("Note"), ["note"]),
    ]

    class Meta:
        model = Group
        fields = [
            "direction",
            "level",
            "textbook",
            "teacher",
            "room",
            "capacity",
            "weekdays",
            "start_time",
            "duration_minutes",
            "start_date",
            "end_date",
            "monthly_price",
            "status",
            "responsible_manager",
            "note",
        ]
        widgets = {
            "start_time": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
            "start_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "end_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "note": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        group = self.instance
        for name in ("start_date", "end_date"):
            self.fields[name].input_formats = DATE_INPUT_FORMATS
        self.fields["direction"].queryset = selectable(
            Direction.objects.all(), [group.direction_id]
        )
        self.fields["level"].queryset = selectable(
            Level.objects.select_related("direction"), [group.level_id]
        )
        self.fields["textbook"].queryset = selectable(Textbook.objects.all(), [group.textbook_id])
        self.fields["room"].queryset = selectable(
            Room.objects.select_related("branch"), [group.room_id]
        )
        self.fields["teacher"].queryset = selectable(active_staff(Role.TEACHER), [group.teacher_id])
        self.fields["responsible_manager"].queryset = selectable(
            active_staff(Role.MANAGER), [group.responsible_manager_id]
        )
        if group.weekdays:
            pattern = pattern_of(group.weekdays)
            self.initial["days_pattern"] = pattern
            other_days = [int(day) for day in from_mask(group.weekdays)]
            self.initial["weekdays"] = other_days if pattern is DaysPattern.OTHER else []
        else:
            self.initial.setdefault("days_pattern", DaysPattern.MWF)

    def clean(self) -> dict:
        cleaned = super().clean()
        pattern = cleaned.get("days_pattern")
        if pattern is None:
            return cleaned
        days = cleaned.get("weekdays") or []
        named = DaysPattern(pattern).mask
        if named is None:
            if not days:
                self.add_error("weekdays", _("Tick at least one day."))
                return cleaned
            cleaned["weekdays"] = to_mask(days)
        elif days and to_mask(days) != named:
            self.add_error("weekdays", _("To pick days yourself, choose “Other days”."))
        else:
            cleaned["weekdays"] = named
        return cleaned


# --- enrollments -------------------------------------------------------------


def _date_field(label, **kwargs) -> forms.DateField:
    return forms.DateField(
        label=label,
        input_formats=DATE_INPUT_FORMATS,
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        **kwargs,
    )


class GroupChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, group: Group) -> str:
        """``Aysulu · Kids 5-6 · MWF 09:00 — 8/12``: the seats help pick."""
        return f"{group} — {seats_label(group)}"


def _contract_field() -> forms.CharField:
    return forms.CharField(label=_("Contract number"), max_length=30, help_text=_("E.g. LS5-598."))


class EnrollForm(StyledFormMixin, forms.Form):
    """Enroll a student in a group; the rules are checked by ``services.enroll``."""

    student = StudentChoiceField(label=_("Student"), queryset=Student.objects.none())
    contract_number = _contract_field()
    start_date = _date_field(
        _("First lesson"), help_text=_("The date of the student's first lesson in the group.")
    )
    textbook_given = forms.BooleanField(label=_("Textbook given"), required=False)

    def __init__(self, *args, students: QuerySet, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["student"].queryset = students


class PickGroupForm(StyledFormMixin, forms.Form):
    """Step one of enrolling from the student card: which group. The
    enrollment itself is the group's «Enroll» page, with the student filled in."""

    group = GroupChoiceField(
        label=_("Group"),
        queryset=Group.objects.none(),
        help_text=_("Only groups with free seats that have not finished."),
    )

    def __init__(self, *args, groups: QuerySet, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["group"].queryset = groups
        if not groups.exists():
            # An empty list alone reads like a broken page.
            self.fields["group"].help_text = _("No group has a free seat right now.")


class TransferForm(StyledFormMixin, forms.Form):
    """Move a student to another group; ``services.transfer`` checks the rules."""

    group = GroupChoiceField(
        label=_("New group"),
        queryset=Group.objects.none(),
        help_text=_("Only groups with free seats that have not finished."),
    )
    start_date = _date_field(
        _("First lesson in the new group"),
        help_text=_("The current enrollment ends the day before."),
    )
    contract_number = _contract_field()

    def __init__(self, *args, groups: QuerySet, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["group"].queryset = groups
        self.fields["contract_number"].help_text = _(
            "Stays the same on a transfer; change it only if the contract changes."
        )


class LeaveForm(StyledFormMixin, forms.Form):
    end_date = _date_field(_("Last day"))
    left_reason = forms.CharField(
        label=_("Reason for leaving"), widget=forms.Textarea(attrs={"rows": 3})
    )
