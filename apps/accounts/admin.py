from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from django.utils.translation import gettext_lazy as _
from simple_history.admin import SimpleHistoryAdmin

from .models import User


@admin.register(User)
class StaffUserAdmin(UserAdmin, SimpleHistoryAdmin):
    list_display = ("username", "first_name", "last_name", "role", "is_active")
    list_filter = ("role", "is_active")
    fieldsets = (
        *UserAdmin.fieldsets,
        (_("CRM"), {"fields": ("role", "phone")}),
    )
    add_fieldsets = (
        *UserAdmin.add_fieldsets,
        (_("CRM"), {"fields": ("role", "first_name", "last_name", "phone")}),
    )
