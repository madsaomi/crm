"""Read-only Django admin for lessons and attendance (changes go through services)."""

from django.contrib import admin

from apps.core.admin import ReadOnlyAuditedAdmin

from .models import Attendance, Lesson


@admin.register(Lesson)
class LessonAdmin(ReadOnlyAuditedAdmin):
    pass


@admin.register(Attendance)
class AttendanceAdmin(ReadOnlyAuditedAdmin):
    pass
