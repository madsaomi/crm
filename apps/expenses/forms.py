from django import forms
from django.utils.translation import gettext_lazy as _

from apps.billing.models import PaymentMethod
from apps.catalog.models import Branch
from apps.ui.forms import StyledFormMixin, SumField, selectable

from .models import Expense


class ExpenseForm(StyledFormMixin, forms.ModelForm):
    amount = SumField(label=_("Sum, UZS"), min_value=1)
    method = forms.ChoiceField(
        label=_("Payment method"), choices=PaymentMethod.choices, widget=forms.RadioSelect
    )
    fieldsets = [
        (
            _("Expense details"),
            ("spent_on", "amount", "category", "branch", "description", "method"),
        )
    ]
    wide_fields = ("description",)

    class Meta:
        model = Expense
        fields = ("spent_on", "amount", "category", "branch", "description", "method")
        widgets = {"spent_on": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["branch"].queryset = selectable(Branch.objects.all(), [self.instance.branch_id])
        self.fields["branch"].empty_label = _("Whole center")
