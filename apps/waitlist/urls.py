"""Waitlist screens, mounted at ``/applications/`` under the ``waitlist``
namespace (``/applications/``, ``/applications/<pk>/``, ``/applications/add/``).
"""

from apps.comments.urls import comment_urls
from apps.ui.urls import archivable_urls

from . import views
from .forms import ApplicationForm

app_name = "waitlist"

urlpatterns = [
    *archivable_urls(
        "applications",
        list_view=views.ApplicationListView,
        section=views.ApplicationSection,
        form_class=ApplicationForm,
        create_view=views.ApplicationCreateView,
        update_view=views.ApplicationUpdateView,
        detail_view=views.ApplicationDetailView,
        archive_view=views.ApplicationArchiveView,
        restore_view=views.ApplicationRestoreView,
    ),
    *comment_urls("applications", host_view=views.ApplicationDetailView),
]
