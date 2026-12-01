"""Money routes, under the ``billing`` namespace."""

from django.urls import path

from . import views
from .realtime import DEBTORS_PATH

app_name = "billing"

urlpatterns = [
    path(DEBTORS_PATH, views.DebtorListView.as_view(), name="debtor_list"),
    path("debtors/export/", views.DebtorListView.as_view(export_xlsx=True), name="debtor_export"),
    path("payments/", views.PaymentListView.as_view(), name="payment_list"),
    path(
        "payments/export/", views.PaymentListView.as_view(export_xlsx=True), name="payment_export"
    ),
    path("groups/<int:pk>/charges/", views.GroupChargesView.as_view(), name="group_charges"),
    path(
        "groups/<int:pk>/charges/create/",
        views.ChargeMonthView.as_view(),
        name="group_charge_month",
    ),
    path(
        "enrollments/<int:pk>/charge/",
        views.ChargeEnrollmentView.as_view(),
        name="enrollment_charge",
    ),
    path(
        "enrollments/<int:pk>/discount/",
        views.DiscountView.as_view(),
        name="enrollment_discount",
    ),
    path(
        "enrollments/<int:pk>/discount/remove/",
        views.RemoveDiscountView.as_view(),
        name="enrollment_discount_remove",
    ),
    path(
        "charges/<int:pk>/recalculate/",
        views.RecalculateChargeView.as_view(),
        name="charge_recalculate",
    ),
    path("charges/<int:pk>/archive/", views.ArchiveChargeView.as_view(), name="charge_archive"),
    path("charges/<int:pk>/restore/", views.ChargeRestoreView.as_view(), name="charge_restore"),
    path("payments/<int:pk>/archive/", views.ArchivePaymentView.as_view(), name="payment_archive"),
    path("payments/<int:pk>/restore/", views.PaymentRestoreView.as_view(), name="payment_restore"),
    path(
        "students/<int:pk>/payments/new/",
        views.PaymentCreateView.as_view(),
        name="student_payment",
    ),
]
