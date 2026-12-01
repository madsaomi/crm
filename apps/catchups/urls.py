"""Catch-up routes, under the ``catchups`` namespace."""

from django.urls import path

from . import views

app_name = "catchups"

urlpatterns = [
    path("queue/", views.QueueView.as_view(), name="queue"),
    path("assign/", views.AssignView.as_view(), name="assign"),
    path("catchups/", views.CatchUpListView.as_view(), name="catchup_list"),
    path("catchups/new/", views.CatchUpCreateView.as_view(), name="catchup_create"),
    path("catchups/<int:pk>/done/", views.MarkDoneView.as_view(), name="catchup_done"),
    path("catchups/<int:pk>/no-show/", views.MarkNoShowView.as_view(), name="catchup_no_show"),
    path("catchups/<int:pk>/cancel/", views.CancelCatchUpView.as_view(), name="catchup_cancel"),
    path("catchups/<int:pk>/archive/", views.CatchUpArchiveView.as_view(), name="catchup_archive"),
    path("catchups/<int:pk>/restore/", views.CatchUpRestoreView.as_view(), name="catchup_restore"),
]
