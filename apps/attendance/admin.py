"""Read-only Django admin for lessons and attendance (changes go through services)."""

from django.contrib import admin

from apps.core.admin import AuditedModelAdmin

from .models import Attendance, Lesson


class _ReadOnlyAuditedAdmin(AuditedModelAdmin):
    actions = ()

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(Lesson)
class LessonAdmin(_ReadOnlyAuditedAdmin):
    pass


@admin.register(Attendance)
class AttendanceAdmin(_ReadOnlyAuditedAdmin):
    pass
