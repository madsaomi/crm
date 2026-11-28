from django.contrib import admin

from apps.core.admin import AuditedModelAdmin

from .models import Comment

admin.site.register(Comment, AuditedModelAdmin)
