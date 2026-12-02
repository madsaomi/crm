from django import forms
from django.contrib.auth import get_user_model
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from apps.ui.forms import StyledFormMixin
from apps.waitlist.policy import can_see_waitlist

from . import policy
from .models import Task


class TaskFieldsForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = Task
        fields = (
            "title",
            "description",
            "assignee",
            "due_date",
            "due_time",
        )
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
            "due_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "due_time": forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
        }

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        assignees = policy.available_assignees(user)
        self.fields["assignee"].queryset = (
            get_user_model()
            .objects.filter(Q(pk__in=assignees.values("pk")) | Q(pk=self.instance.assignee_id))
            .order_by("last_name", "first_name", "username")
        )


class TaskForm(TaskFieldsForm):
    class Meta(TaskFieldsForm.Meta):
        fields = (*TaskFieldsForm.Meta.fields, "student", "group", "application")

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, user=user, **kwargs)
        fields = {
            "student": policy.linkable_students(user),
            "group": policy.linkable_groups(user),
            "application": policy.linkable_applications(user).select_related(
                "student", "direction", "level__direction"
            ),
        }
        for name, choices in fields.items():
            current = getattr(self.instance, f"{name}_id")
            if current and not choices.filter(pk=current).exists():
                # Preserve an archived or now-inaccessible link on edits. Do not
                # offer its label or let a blank option silently detach it.
                for link_field in fields:
                    self.fields.pop(link_field)
                break
            self.fields[name].queryset = choices
        if "application" in self.fields and not can_see_waitlist(user):
            self.fields["application"].widget = forms.HiddenInput()


class ResultForm(StyledFormMixin, forms.ModelForm):
    result = forms.CharField(label=_("Result"), widget=forms.Textarea(attrs={"rows": 3}))

    class Meta:
        model = Task
        fields = ("result",)
