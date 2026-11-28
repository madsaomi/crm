from django.urls import path

from . import views

app_name = "staff"

urlpatterns = [
    path("", views.StaffListView.as_view(), name="list"),
    path("add/", views.StaffCreateView.as_view(), name="create"),
    path("<int:pk>/edit/", views.StaffUpdateView.as_view(), name="update"),
    path("<int:pk>/password/", views.StaffPasswordView.as_view(), name="password"),
    path(
        "<int:pk>/deactivate/",
        views.StaffActivationView.as_view(activate=False),
        name="deactivate",
    ),
    path("<int:pk>/activate/", views.StaffActivationView.as_view(activate=True), name="activate"),
]
