"""Read-only Django admin for catch-ups (changes go through services)."""

from django.contrib import admin

from apps.core.admin import ReadOnlyAuditedAdmin

from .models import CatchUp


@admin.register(CatchUp)
class CatchUpAdmin(ReadOnlyAuditedAdmin):
    pass
