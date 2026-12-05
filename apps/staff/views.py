"""Staff screens: list, add, edit, set password, activate / deactivate.

Staff are never deleted or archived: leaving the centre means
``is_active = False``, which blocks sign-in but keeps history intact.
Self-protection rules live in ``apps.staff.policy``.
"""

from __future__ import annotations

from functools import cached_property
from typing import Any

from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.generic import FormView

from apps.accounts.models import User
from apps.accounts.roles import Role
from apps.audit.events import record_event
from apps.audit.models import EventKind
from apps.catalog.choices import branch_choices
from apps.ui.listing import Column, ListFilter, RowAction
from apps.ui.views import (
    FilteredListView,
    RowActionView,
    ScreenMixin,
    WriteCreateView,
    WriteRequiredMixin,
    WriteUpdateView,
)

from .forms import StaffCreateForm, StaffPasswordForm, StaffUpdateForm
from .policy import STAFF_READ_ROLES, can_change_access, can_manage_account, manageable_staff


class StaffSection(ScreenMixin):
    """Shared by every staff screen: sidebar item, list URL, model."""

    model = User
    # A menu item of its own (Administration), no longer under reference data.
    section_key = "staff"
    list_url_name = "staff:list"
    read_roles = STAFF_READ_ROLES


def _active_choices(user):
    return [("1", gettext_lazy("Active")), ("0", gettext_lazy("Deactivated"))]


def _can_manage(obj: User, user: User) -> bool:
    return can_manage_account(user, obj)


def _can_deactivate(obj: User, user: User) -> bool:
    return obj.is_active and can_change_access(user, obj)


def _is_deactivated(obj: User, user: User) -> bool:
    return not obj.is_active and can_manage_account(user, obj)


class StaffListView(StaffSection, FilteredListView):
    create_url_name = "staff:create"

    def get_row_badge(self, obj: User) -> str | None:
        # Staff are deactivated, never archived.
        return None if obj.is_active else _("Deactivated")

    search_fields = ("username", "first_name", "last_name", "phone")
    prefetch_related = ("branches",)
    filters = (
        ListFilter(
            param="role",
            label=gettext_lazy("Role"),
            lookup="role",
            choices=lambda user: Role.choices,
        ),
        ListFilter(
            param="branch", label=gettext_lazy("Branch"), lookup="branches", choices=branch_choices
        ),
        ListFilter(
            param="active",
            label=gettext_lazy("Status"),
            lookup="is_active",
            choices=_active_choices,
        ),
    )
    columns = (
        Column(
            label=gettext_lazy("Full name"),
            value=lambda u: u.get_full_name() or u.get_username(),
            sort="last_name",
        ),
        Column(label=gettext_lazy("Username"), value="username"),
        Column(label=gettext_lazy("Role"), value=lambda u: u.get_role_display(), sort="role"),
        Column(
            label=gettext_lazy("Branches"),
            value=lambda u: ", ".join(b.name for b in u.branches.all()) or "—",
        ),
        # No status column: a deactivated row is muted with a pill (get_row_badge),
        # the way archived rows are on the reference lists.
        Column(label=gettext_lazy("Phone"), value="phone"),
    )
    empty_text = gettext_lazy("No staff yet.")

    def get_base_queryset(self):
        return User.objects.order_by("last_name", "first_name", "username")

    def get_row_actions(self) -> tuple[RowAction, ...]:
        return (
            RowAction(label=gettext_lazy("Edit"), url_name="staff:update", visible=_can_manage),
            RowAction(
                label=gettext_lazy("Set password"), url_name="staff:password", visible=_can_manage
            ),
            RowAction(
                label=gettext_lazy("Deactivate"),
                url_name="staff:deactivate",
                method="post",
                style="btn btn-danger",
                confirm=gettext_lazy(
                    "Deactivate this account? The person will not be able to sign in."
                ),
                visible=_can_deactivate,
            ),
            RowAction(
                label=gettext_lazy("Activate"),
                url_name="staff:activate",
                method="post",
                visible=_is_deactivated,
            ),
        )


class StaffCreateView(StaffSection, WriteCreateView):
    form_class = StaffCreateForm


class StaffUpdateView(StaffSection, WriteUpdateView):
    form_class = StaffUpdateForm

    def get_queryset(self):
        # A superuser's account is not edited by a CRM administrator.
        return manageable_staff(self.request.user)

    def get_form_kwargs(self) -> dict[str, Any]:
        return {**super().get_form_kwargs(), "actor": self.request.user}


class StaffPasswordView(StaffSection, WriteRequiredMixin, FormView):
    """The role check runs in ``dispatch`` before the person is looked up."""

    template_name = "ui/form.html"
    form_class = StaffPasswordForm

    @cached_property
    def staff_member(self) -> User:
        return get_object_or_404(manageable_staff(self.request.user), pk=self.kwargs["pk"])

    def get_success_url(self) -> str:
        return self.get_list_url()

    def get_form_kwargs(self) -> dict[str, Any]:
        return {**super().get_form_kwargs(), "user": self.staff_member}

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["page_title"] = _("Set password: %(who)s") % {"who": self.staff_member}
        return context

    def form_valid(self, form: StaffPasswordForm) -> HttpResponse:
        form.save()
        # The password itself never reaches history; the change is a journal event.
        record_event(
            EventKind.PASSWORD_CHANGED,
            self.request,
            user=self.request.user,
            target=str(self.staff_member),
            details={"staff_pk": self.staff_member.pk},
        )
        messages.success(
            self.request, _("Password changed for %(who)s.") % {"who": self.staff_member}
        )
        return redirect(self.get_success_url())


class StaffActivationView(StaffSection, RowActionView):
    activate: bool = True

    def get_queryset(self):
        return manageable_staff(self.request.user)

    def perform(self, obj: User) -> None:
        if not self.activate and not can_change_access(self.request.user, obj):
            messages.error(self.request, _("You cannot deactivate your own account."))
            return
        if obj.is_active == self.activate:
            return
        obj.is_active = self.activate
        obj.save(update_fields=["is_active"])
        text = _("%(who)s activated.") if self.activate else _("%(who)s deactivated.")
        messages.success(self.request, text % {"who": obj})
