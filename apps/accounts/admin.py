from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from django.utils.translation import gettext_lazy as _
from simple_history.admin import SimpleHistoryAdmin

from .models import User


@admin.register(User)
class StaffUserAdmin(UserAdmin, SimpleHistoryAdmin):
    """Branch assignments are edited on the branch (``Branch.staff``) or in the staff screens."""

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

    def has_delete_permission(self, request, obj=None) -> bool:
        # Staff are deactivated, never deleted: their names stay on history rows.
        return False
