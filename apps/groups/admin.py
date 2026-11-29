"""Groups in the Django admin (superuser maintenance), going through the same
services as the CRM screens so the admin cannot break their rules."""

from django.contrib import admin

from apps.core.admin import AuditedModelAdmin

from . import services
from .models import Enrollment, Group


@admin.register(Group)
class GroupAdmin(AuditedModelAdmin):
    """Save, archive and restore under the services' locks and checks."""

    def save_model(self, request, obj: Group, form, change: bool) -> None:
        services.save_group(obj, by=request.user)

    def _archive_one(self, obj: Group, by) -> bool:
        return services.archive_group(obj, by=by)

    def _restore_one(self, obj: Group, by) -> bool:
        return services.restore_group(obj, by=by)


@admin.register(Enrollment)
class EnrollmentAdmin(AuditedModelAdmin):
    """Read-only: enrollments change only through ``services`` (enroll,
    transfer, leave), which lock the group and keep its seats right."""

    actions = ()

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False
