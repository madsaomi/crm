"""Forms of the waitlist screens. Field names are the model fields they fill,
so a service's ``ValidationError`` lands next to the right input; the test
results are the inline formset of the application form, like a student's
contacts."""

from __future__ import annotations

from django import forms
from django.db.models import QuerySet
from django.utils.translation import gettext_lazy as _

from apps.catalog.models import Branch, Direction, Level
from apps.groups.weekdays import DaysPattern, day_choices, from_mask, pattern_of, to_mask
from apps.students.forms import StudentChoiceField
from apps.students.models import Student
from apps.ui.forms import ArchivingInlineFormSet, StyledFormMixin, selectable

from .models import Application, ApplicationStatus, TestScore

DATE_INPUT_FORMATS = ["%Y-%m-%d", "%d.%m.%Y"]

# The days of the week a group may meet on: any set, or none at all.
DAYS_CHOICES = [("", _("Any days")), *DaysPattern.choices]


def _strict_field(label) -> forms.BooleanField:
    """«Desirable» or «Strictly»: a radio pair over the model's boolean."""
    return forms.BooleanField(
        label=label,
        required=False,
        initial=False,
        widget=forms.RadioSelect(
            choices=[(False, _("Desirable")), (True, _("Strictly"))],
        ),
    )


class ApplicationForm(StyledFormMixin, forms.ModelForm):
    """An application: the student, the direction and level, preferences, status.

    The days are a quick pick (any / MWF / TTS) or your own set, as in the
    group form; they are stored in the model's ``days`` mask. ``status``
    «Enrolled» is set by the enrollment itself, so the form does not offer it,
    and once the application is enrolled the status is read-only: changing it
    would drop the link to the enrollment.
    """

    student = StudentChoiceField(label=_("Student"), queryset=Student.objects.none())
    days_pattern = forms.ChoiceField(
        label=_("Days"),
        choices=DAYS_CHOICES,
        required=False,
        widget=forms.RadioSelect,
    )
    weekdays = forms.TypedMultipleChoiceField(
        label=_("Other days"),
        choices=day_choices,
        coerce=int,
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text=_("Only for “Other days”: tick each day of the week, Sunday included."),
    )
    branch_strict = _strict_field(_("Branch preference"))
    days_strict = _strict_field(_("Days preference"))
    time_strict = _strict_field(_("Time preference"))

    field_order = [
        "student",
        "direction",
        "level",
        "branch",
        "branch_strict",
        "days_pattern",
        "weekdays",
        "days_strict",
        "time_from",
        "time_to",
        "time_strict",
        "constraints",
        "status",
        "status_reason",
        "contact_after",
    ]

    class Meta:
        model = Application
        fields = [
            "student",
            "direction",
            "level",
            "branch",
            "branch_strict",
            "days_strict",
            "time_from",
            "time_to",
            "time_strict",
            "constraints",
            "status",
            "status_reason",
            "contact_after",
        ]
        widgets = {
            "time_from": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
            "time_to": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
            "contact_after": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "constraints": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, students: QuerySet | None = None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        application = self.instance
        self.fields["student"].queryset = (
            students if students is not None else Student.objects.none()
        )
        self.fields["direction"].queryset = selectable(
            Direction.objects.all(), [application.direction_id]
        )
        self.fields["level"].queryset = selectable(
            Level.objects.select_related("direction"), [application.level_id]
        )
        self.fields["branch"].queryset = selectable(Branch.objects.all(), [application.branch_id])
        self.fields["contact_after"].input_formats = DATE_INPUT_FORMATS
        self.fields["status"].choices = self._status_choices(application.status)
        if application.status == ApplicationStatus.ENROLLED:
            # Moving an enrolled application on would drop its enrollment
            # link; the service is the only way in, so the field is read-only.
            self.fields["status"].disabled = True
        if application.days:
            pattern = pattern_of(application.days)
            self.initial["days_pattern"] = pattern.value
            other_days = [int(day) for day in from_mask(application.days)]
            self.initial["weekdays"] = other_days if pattern is DaysPattern.OTHER else []
        else:
            self.initial.setdefault("days_pattern", "")

    @staticmethod
    def _status_choices(current: str) -> list[tuple[str, str]]:
        """«Enrolled» is not chosen by hand; an enrolled application still shows it."""
        return [
            (value, label)
            for value, label in ApplicationStatus.choices
            if value != ApplicationStatus.ENROLLED or current == ApplicationStatus.ENROLLED
        ]

    def clean(self) -> dict:
        cleaned = super().clean()
        pattern = cleaned.get("days_pattern") or ""
        days = cleaned.get("weekdays") or []
        if not pattern:
            mask = None
        elif (named := DaysPattern(pattern).mask) is not None:
            if days and to_mask(days) != named:
                self.add_error("weekdays", _("To pick days yourself, choose “Other days”."))
                return cleaned
            mask = named
        else:
            if not days:
                self.add_error("weekdays", _("Tick at least one day."))
                return cleaned
            mask = to_mask(days)
        # ``days`` is not a form field (the mask is built from the two fields
        # above), so set it on the instance the form is about to save.
        self.instance.days = mask
        return cleaned


class TestScoreForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = TestScore
        fields = ["name", "score", "max_score"]
        widgets = {
            "score": forms.NumberInput(attrs={"min": 0}),
            "max_score": forms.NumberInput(attrs={"min": 1}),
        }


TestScoreFormSet = forms.inlineformset_factory(
    Application,
    TestScore,
    form=TestScoreForm,
    formset=ArchivingInlineFormSet,
    extra=1,
    can_delete=True,
)
