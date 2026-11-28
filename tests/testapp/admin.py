from django.contrib import admin

from apps.core.admin import AuditedModelAdmin

from .models import Note


@admin.register(Note)
class NoteAdmin(AuditedModelAdmin):
    list_display = ("text", "archived_at")
