"""Read-only Django admin for contracts (changes go through services)."""

from django.contrib import admin

from apps.core.admin import ReadOnlyAuditedAdmin

from .models import Contract


@admin.register(Contract)
class ContractAdmin(ReadOnlyAuditedAdmin):
    pass
