"""Student screens, mounted at the site root under the ``students`` namespace
(``/students/``, ``/students/<pk>/``, ``/students/add/``, ...)."""

from apps.comments.urls import comment_urls
from apps.ui.urls import archivable_urls

from . import views
from .forms import StudentForm

app_name = "students"

urlpatterns = [
    *archivable_urls(
        "students",
        list_view=views.StudentListView,
        section=views.StudentSection,
        form_class=StudentForm,
        create_view=views.StudentCreateView,
        update_view=views.StudentUpdateView,
        detail_view=views.StudentDetailView,
    ),
    *comment_urls("students", host_view=views.StudentDetailView),
]
