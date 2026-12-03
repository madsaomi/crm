from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils.translation import gettext, pgettext_lazy
from django.utils.translation import gettext_lazy as _

from apps.billing.models import PaymentMethod
from apps.catalog.models import Branch
from apps.core.models import AuditedModel
from apps.core.money import format_sum
from apps.core.months import validate_supported


class ExpenseCategory(models.TextChoices):
    """ASSUMPTION(Q-27): categories are fixed; salary is entered as one amount."""

    RENT = "rent", _("Rent")
    SALARY = "salary", _("Salary")
    UTILITIES = "utilities", _("Utilities")
    MARKETING = "marketing", _("Advertising")
    SUPPLIES = "supplies", _("Office supplies and materials")
    EQUIPMENT = "equipment", _("Equipment")
    TAXES = "taxes", _("Taxes and fees")
    OTHER = "other", pgettext_lazy("expense category", "Other")


class Expense(AuditedModel):
    spent_on = models.DateField(_("date"), validators=[validate_supported])
    amount = models.PositiveIntegerField(_("sum, UZS"), validators=[MinValueValidator(1)])
    category = models.CharField(_("category"), max_length=20, choices=ExpenseCategory.choices)
    branch = models.ForeignKey(
        Branch, verbose_name=_("branch"), on_delete=models.PROTECT, blank=True, null=True
    )
    description = models.CharField(_("description"), max_length=200, blank=True)
    paid_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("entered by"),
        on_delete=models.PROTECT,
        related_name="+",
    )
    method = models.CharField(_("payment method"), max_length=20, choices=PaymentMethod.choices)

    history_formatters = {"amount": format_sum}

    create_title = _("New expense")

    class Meta(AuditedModel.Meta):
        verbose_name = _("expense")
        verbose_name_plural = _("expenses")
        ordering = ["-spent_on", "-pk"]
        indexes = [models.Index(fields=["spent_on"], name="expense_spent_on_idx")]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="expense_amount_positive"),
        ]

    def __str__(self) -> str:
        return f"{self.spent_on:%d.%m.%Y} · {format_sum(self.amount)}"

    def get_absolute_url(self) -> str:
        return reverse("expenses:expense_detail", args=[self.pk])

    @property
    def amount_display(self) -> str:
        return format_sum(self.amount)

    def clean(self) -> None:
        super().clean()
        self.description = (self.description or "").strip()
        if self.category == ExpenseCategory.OTHER and not self.description:
            raise ValidationError({"description": gettext("Describe the other expense.")})
