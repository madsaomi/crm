"""Money routes, under the ``billing`` namespace."""

from django.urls import path

from . import views

app_name = "billing"

urlpatterns = [
    path("debtors/", views.DebtorListView.as_view(), name="debtor_list"),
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
    path(
        "students/<int:pk>/payments/new/",
        views.PaymentCreateView.as_view(),
        name="student_payment",
    ),
]
