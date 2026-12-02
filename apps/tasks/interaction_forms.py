from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.ui.forms import StyledFormMixin

from .models import InteractionDirection, InteractionKind


class InteractionForm(StyledFormMixin, forms.Form):
    kind = forms.ChoiceField(label=_("Contact method"), choices=InteractionKind.choices)
    direction = forms.ChoiceField(
        label=_("Incoming or outgoing"), choices=InteractionDirection.choices
    )
    at = forms.DateTimeField(
        label=_("Contact date and time"),
        required=False,
        help_text=_("Leave blank to use the current time."),
        widget=forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local"}),
    )
    summary = forms.CharField(label=_("Summary"), widget=forms.Textarea(attrs={"rows": 2}))
    next_step = forms.CharField(
        label=_("Next step"), required=False, widget=forms.Textarea(attrs={"rows": 2})
    )
    create_task = forms.BooleanField(
        label=_("Create a task for this step"),
        required=False,
        widget=forms.CheckboxInput(attrs={"x-model": "followup"}),
    )
    followup_due_date = forms.DateField(
        label=_("Task due date"),
        required=False,
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )

    def clean_at(self):
        return self.cleaned_data["at"] or timezone.now()

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("create_task") and not cleaned.get("followup_due_date"):
            self.add_error("followup_due_date", _("Choose a due date for the task."))
        return cleaned
