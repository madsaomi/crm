"""Forms of the contract screens. Field names are the model fields they fill,
so a service's ``ValidationError`` lands next to the right input."""

from __future__ import annotations

from django import forms
from django.utils.translation import gettext_lazy as _

from apps.ui.forms import StyledFormMixin

from .models import Contract


class ContractForm(StyledFormMixin, forms.ModelForm):
    """A contract: its number (only when drawing it up), status, dates, scan and comment."""

    class Meta:
        model = Contract
        fields = ("number", "status", "signed_on", "terminated_on", "scan", "comment")
        widgets = {
            "signed_on": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "terminated_on": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            # Never the default ClearableFileInput: it links the stored file
            # through MEDIA_URL, and a scan is served only by the protected view.
            "scan": forms.FileInput(attrs={"accept": ".pdf,.jpg,.jpeg,.png"}),
        }

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        if self.instance.pk:  # the number is the identity of the contract
            self.fields["number"].disabled = True


class ArchiveForm(StyledFormMixin, forms.Form):
    """Cancelling a contract made by mistake: the reason is required."""

    archive_reason = forms.CharField(label=_("Reason"), max_length=200)
