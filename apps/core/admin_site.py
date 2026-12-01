from django.contrib.admin import AdminSite
from django.contrib.admin.forms import AdminAuthenticationForm
from django.http import HttpRequest

from apps.accounts.forms import INVALID_LOGIN


class SuperuserAuthenticationForm(AdminAuthenticationForm):
    error_messages = {"invalid_login": INVALID_LOGIN, "inactive": INVALID_LOGIN}


class SuperuserAdminSite(AdminSite):
    """The Django admin is a maintenance tool for superusers only.

    CRM roles (admin, manager, teacher, supporter) never grant access here:
    every CRM screen is built separately and guarded by
    ``apps.accounts.roles``. This keeps a single, explicit access model for
    day-to-day work.
    """

    login_form = SuperuserAuthenticationForm

    def has_permission(self, request: HttpRequest) -> bool:
        user = request.user
        return user.is_active and user.is_superuser
