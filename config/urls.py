from django.contrib import admin
from django.contrib.auth.views import LoginView
from django.urls import include, path

from apps.accounts.forms import SignInForm
from apps.ui.search_views import QuickSearchView

urlpatterns = [
    path("admin/", admin.site.urls),
    path("accounts/login/", LoginView.as_view(authentication_form=SignInForm), name="login"),
    path("accounts/", include("django.contrib.auth.urls")),
    path("i18n/", include("django.conf.urls.i18n")),
    path("search/", QuickSearchView.as_view(), name="quick_search"),
    path("references/", include("apps.catalog.urls")),
    path("staff/", include("apps.staff.urls")),
    path("schedule/", include("apps.schedule.urls")),
    path("", include("apps.students.urls")),
    path("", include("apps.groups.urls")),
    path("", include("apps.attendance.urls")),
    path("", include("apps.billing.urls")),
    path("", include("apps.expenses.urls")),
    path("", include("apps.contracts.urls")),
    path("", include("apps.waitlist.urls")),
    path("", include("apps.tasks.urls")),
    path("", include("apps.dashboard.urls")),
    path("catchups/", include("apps.catchups.urls")),
    path("audit/", include("apps.audit.urls")),
]
