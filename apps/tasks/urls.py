from django.urls import path

from apps.ui.urls import archivable_urls

from . import bulk, views
from .forms import TaskForm
from .interaction_views import interaction_patterns

app_name = "tasks"
urlpatterns = [
    *archivable_urls(
        "tasks",
        list_view=views.TaskListView,
        section=views.TaskSection,
        form_class=TaskForm,
        create_view=views.TaskCreateView,
        update_view=views.TaskUpdateView,
        archive_view=views.TaskArchiveView,
        restore_view=views.TaskRestoreView,
        detail_view=views.TaskDetailView,
    ),
    path("tasks/<int:pk>/close/", views.TaskCloseView.as_view(), name="task_close"),
    path("tasks/<int:pk>/reopen/", views.TaskReopenView.as_view(), name="task_reopen"),
    path("tasks/home/<slug:fragment>/", views.home_fragment, name="home_fragment"),
    path("tasks/bulk/<slug:source_key>/", bulk.bulk_create, name="bulk_create"),
    *interaction_patterns,
]
