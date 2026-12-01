"""Read-only Django admin for applications and their test results (changes go
through services)."""

from django.contrib import admin

from apps.core.admin import ReadOnlyAuditedAdmin

from .models import Application, TestScore


@admin.register(Application)
class ApplicationAdmin(ReadOnlyAuditedAdmin):
    list_display = ("student", "direction", "level", "status", "created_at")
    list_select_related = ("student", "direction", "level")


@admin.register(TestScore)
class TestScoreAdmin(ReadOnlyAuditedAdmin):
    list_display = ("application", "name", "score", "max_score")
    list_select_related = ("application",)
