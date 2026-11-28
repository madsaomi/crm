from __future__ import annotations

from django import forms
from django.contrib.auth.forms import SetPasswordForm, UserCreationForm
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import User
from apps.catalog.models import Branch
from apps.catalog.services import set_staff_branches
from apps.ui.forms import StyledFormMixin, selectable

from .policy import can_change_access

PROFILE_FIELDS = ["username", "first_name", "last_name", "phone", "role"]


class StaffProfileMixin(forms.ModelForm):
    """Shared by the add and edit forms.

    * A first name is required.
    * ``branches`` is the reverse side of ``Branch.staff``; it is not a field
      on ``User``, so it is declared here and saved explicitly.
    * Only open branches are offered, plus any the person already works at.
    """

    branches = forms.ModelMultipleChoiceField(
        label=_("Branches"),
        queryset=Branch.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text=_("Branches this person works at."),
    )

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["first_name"].required = True
        # all_objects: ``user.branches`` hides archived branches, but they are
        # still assigned and must survive an edit (OO-010).
        current = (
            list(Branch.all_objects.filter(staff=self.instance).values_list("pk", flat=True))
            if self.instance.pk
            else []
        )
        self.fields["branches"].queryset = selectable(Branch.objects.all(), current)
        self.fields["branches"].initial = current

    def _save_m2m(self) -> None:
        super()._save_m2m()
        set_staff_branches(self.instance, self.cleaned_data["branches"])


class StaffCreateForm(StyledFormMixin, StaffProfileMixin, UserCreationForm):
    field_order = [*PROFILE_FIELDS, "branches", "password1", "password2"]

    class Meta(UserCreationForm.Meta):
        model = User
        fields = PROFILE_FIELDS


class StaffUpdateForm(StyledFormMixin, StaffProfileMixin):
    """``actor`` is the signed-in administrator; they cannot change their own role."""

    class Meta:
        model = User
        fields = PROFILE_FIELDS

    def __init__(self, *args, actor: User, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        if not can_change_access(actor, self.instance):
            role = self.fields["role"]
            role.disabled = True
            role.help_text = _("You cannot change your own role.")


class StaffPasswordForm(StyledFormMixin, SetPasswordForm):
    """An administrator sets a new password for a staff member (typed twice)."""
