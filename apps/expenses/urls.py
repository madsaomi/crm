from django.urls import path

from apps.ui.urls import archivable_urls

from . import views
from .forms import ExpenseForm

app_name = "expenses"
urlpatterns = archivable_urls(
    "expenses",
    list_view=views.ExpenseListView,
    form_class=ExpenseForm,
    section=views.ExpenseSection,
    create_view=views.ExpenseCreateView,
    update_view=views.ExpenseUpdateView,
    detail_view=views.ExpenseDetailView,
    archive_view=views.ExpenseArchiveView,
    restore_view=views.ExpenseRestoreView,
) + [
    path("profit/", views.ProfitReportView.as_view(), name="profit_report"),
    path(
        "expenses/export/",
        views.ExpenseListView.as_view(export_xlsx=True),
        name="expense_export",
    ),
]
