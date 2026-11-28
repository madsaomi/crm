from django.contrib import admin

from apps.core.admin import AuditedModelAdmin

from .models import Branch, Direction, Level, Room, Textbook

for model in (Branch, Room, Direction, Level, Textbook):
    admin.site.register(model, AuditedModelAdmin)
