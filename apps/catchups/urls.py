"""Catch-up routes, under the ``catchups`` namespace and the ``/catchups/``
prefix (``config/urls.py``)."""

from django.urls import path

from . import views

app_name = "catchups"

urlpatterns = [
    path("", views.CatchUpListView.as_view(), name="catchup_list"),
    path("queue/", views.QueueView.as_view(), name="queue"),
    path("assign/", views.AssignView.as_view(), name="assign"),
    path("new/", views.CatchUpCreateView.as_view(), name="catchup_create"),
    path("<int:pk>/edit/", views.CatchUpUpdateView.as_view(), name="catchup_update"),
    path("<int:pk>/done/", views.MarkDoneView.as_view(), name="catchup_done"),
    path("<int:pk>/no-show/", views.MarkNoShowView.as_view(), name="catchup_no_show"),
    path("<int:pk>/cancel/", views.CancelCatchUpView.as_view(), name="catchup_cancel"),
    path("<int:pk>/archive/", views.CatchUpArchiveView.as_view(), name="catchup_archive"),
    path("<int:pk>/restore/", views.CatchUpRestoreView.as_view(), name="catchup_restore"),
]
