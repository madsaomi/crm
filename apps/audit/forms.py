from django import forms
from django.contrib.auth import get_user_model
from django.utils.translation import gettext_lazy as _

from apps.ui.history import Action

from .journal import EVENT_SECTIONS
from .models import EventKind
from .sources import archive_models, history_models, section_labels


def _choices(labels):
    return [("", _("All")), *sorted(labels.items(), key=lambda pair: str(pair[1]).casefold())]


class TrashFiltersForm(forms.Form):
    section = forms.ChoiceField(label=_("Section"), required=False)
    date_from = forms.DateField(label=_("From date"), required=False)
    date_to = forms.DateField(label=_("To date"), required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["section"].choices = _choices(self.section_labels())
        for name in ("date_from", "date_to"):
            self.fields[name].widget = forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})
        for field in self.fields.values():
            field.widget.attrs["class"] = "input"

    def section_labels(self):
        return section_labels(archive_models())

    def clean(self):
        data = super().clean()
        start, end = data.get("date_from"), data.get("date_to")
        if start and end and start > end:
            self.add_error("date_to", _("The end date cannot be before the start date."))
        return data


class JournalFiltersForm(TrashFiltersForm):
    field_order = ("actor", "date_from", "date_to", "action", "section")
    actor = forms.ModelChoiceField(
        queryset=get_user_model().objects.order_by("last_name", "first_name", "username"),
        label=_("Staff member"),
        empty_label=_("All"),
        required=False,
    )
    action = forms.ChoiceField(label=_("Action"), required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["action"].choices = _choices(
            {action.value: action.label for action in Action} | dict(EventKind.choices)
        )

    def section_labels(self):
        return section_labels(history_models()) | EVENT_SECTIONS
