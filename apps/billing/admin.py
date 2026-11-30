"""Read-only Django admin for money rows (changes go through services)."""

from django.contrib import admin

from apps.core.admin import ReadOnlyAuditedAdmin

from .models import Charge, Discount, Payment


@admin.register(Charge)
class ChargeAdmin(ReadOnlyAuditedAdmin):
    pass


@admin.register(Discount)
class DiscountAdmin(ReadOnlyAuditedAdmin):
    pass


@admin.register(Payment)
class PaymentAdmin(ReadOnlyAuditedAdmin):
    pass
