from django.contrib import admin

from apps.core.admin import AuditedModelAdmin

from .models import Contact, Family, Student

for model in (Student, Contact, Family):
    admin.site.register(model, AuditedModelAdmin)
