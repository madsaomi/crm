"""Contract routes, under the ``contracts`` namespace."""

from django.urls import path

from . import views

app_name = "contracts"

urlpatterns = [
    path(
        "students/<int:student_pk>/contracts/new/",
        views.ContractCreateView.as_view(),
        name="student_contract_create",
    ),
    path("contracts/<int:pk>/edit/", views.ContractUpdateView.as_view(), name="contract_update"),
    path(
        "contracts/<int:pk>/archive/", views.ContractArchiveView.as_view(), name="contract_archive"
    ),
    path(
        "contracts/<int:pk>/restore/", views.ContractRestoreView.as_view(), name="contract_restore"
    ),
    path("contracts/<int:pk>/scan/", views.ContractScanView.as_view(), name="contract_scan"),
    path("contracts/<int:pk>/", views.ContractDetailView.as_view(), name="contract_detail"),
]
