"""Student screens, mounted at the site root under the ``students`` namespace
(``/students/``, ``/students/<pk>/``, ``/students/add/``, ...)."""

from django.urls import path

from apps.comments.urls import comment_urls
from apps.ui.urls import archivable_urls

from . import import_views, views
from .forms import StudentForm

app_name = "students"

urlpatterns = [
    path(
        "students/picker/",
        views.StudentPickerView.as_view(),
        name="student_picker",
    ),
    path(
        "students/export/", views.StudentListView.as_view(export_xlsx=True), name="student_export"
    ),
    path("students/import/", import_views.upload, name="student_import"),
    path("students/import/<int:pk>/", import_views.preview, name="student_import_preview"),
    path(
        "students/<int:pk>/timeline/",
        views.StudentTimelineView.as_view(),
        name="student_timeline",
    ),
    *archivable_urls(
        "students",
        list_view=views.StudentListView,
        section=views.StudentSection,
        form_class=StudentForm,
        create_view=views.StudentCreateView,
        update_view=views.StudentUpdateView,
        detail_view=views.StudentDetailView,
        archive_view=views.StudentArchiveView,
    ),
    *comment_urls("students", host_view=views.StudentDetailView),
]
