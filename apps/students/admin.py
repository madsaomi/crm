from django.contrib import admin

from apps.core.admin import AuditedModelAdmin

from .archiving import archive_student
from .models import Contact, Family, Student


@admin.register(Student)
class StudentAdmin(AuditedModelAdmin):
    """Archive through the same rules as the screen (no active enrollments)."""

    def _archive_one(self, obj: Student, by) -> bool:
        return archive_student(obj, by=by)


for model in (Contact, Family):
    admin.site.register(model, AuditedModelAdmin)
