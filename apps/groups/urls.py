"""Group screens, mounted at ``/groups/`` under the ``groups`` namespace.

Enrollment pages are nested under their group: ``groups/<pk>/enroll/``,
``groups/<pk>/enrollments/<enrollment_pk>/transfer/`` and ``.../leave/``.
"""

from django.urls import path

from apps.comments.urls import comment_urls
from apps.ui.urls import archivable_urls

from . import views
from .forms import GroupForm

app_name = "groups"

urlpatterns = [
    path("groups/export/", views.GroupListView.as_view(export_xlsx=True), name="group_export"),
    *archivable_urls(
        "groups",
        list_view=views.GroupListView,
        section=views.GroupSection,
        form_class=GroupForm,
        create_view=views.GroupCreateView,
        update_view=views.GroupUpdateView,
        detail_view=views.GroupDetailView,
        archive_view=views.GroupArchiveView,
        restore_view=views.GroupRestoreView,
    ),
    *comment_urls("groups", host_view=views.GroupDetailView),
    path("groups/<int:pk>/enroll/", views.EnrollView.as_view(), name="group_enroll"),
    path(
        "groups/enroll-student/<int:student_pk>/",
        views.StudentEnrollPickView.as_view(),
        name="student_enroll",
    ),
    path(
        "groups/<int:pk>/enrollments/<int:enrollment_pk>/",
        views.EnrollmentDetailView.as_view(),
        name="group_enrollment_detail",
    ),
    path(
        "groups/<int:pk>/enrollments/<int:enrollment_pk>/transfer/",
        views.TransferView.as_view(),
        name="group_enrollment_transfer",
    ),
    path(
        "groups/<int:pk>/enrollments/<int:enrollment_pk>/leave/",
        views.LeaveView.as_view(),
        name="group_enrollment_leave",
    ),
]
