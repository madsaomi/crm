from django.urls import path

from . import views

app_name = "audit"
urlpatterns = [
    path("", views.JournalView.as_view(), name="journal"),
    path("trash/", views.TrashView.as_view(), name="trash"),
    path("trash/<str:section>/<int:pk>/restore/", views.TrashRestoreView.as_view(), name="restore"),
    path("events/<int:pk>/unlock/", views.UnlockView.as_view(), name="unlock"),
]
