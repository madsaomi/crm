"""View guards built on ``apps.accounts.roles.can_act_as``.

Kept apart from ``roles`` because these import Django's auth views/forms,
which need the user model to be loaded first.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import ParamSpec

from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import AccessMixin
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.http import HttpRequest, HttpResponse

from .roles import Role, can_act_as

P = ParamSpec("P")


def role_required(
    role: Role, *more_roles: Role
) -> Callable[[Callable[P, HttpResponse]], Callable[P, HttpResponse]]:
    """Function-view decorator: sign-in required, then 403 unless ``can_act_as``."""

    def decorator(view: Callable[P, HttpResponse]) -> Callable[P, HttpResponse]:
        @wraps(view)
        def wrapped(*args: P.args, **kwargs: P.kwargs) -> HttpResponse:
            request: HttpRequest = args[0]  # type: ignore[assignment]
            if not can_act_as(request.user, role, *more_roles):
                raise PermissionDenied
            return view(*args, **kwargs)

        return login_required(wrapped)

    return decorator


class RoleRequiredMixin(AccessMixin):
    """Class-based-view counterpart of ``role_required``.

    Set ``allowed_roles = (Role.MANAGER, ...)`` on the view.
    """

    allowed_roles: tuple[Role, ...] = ()

    def dispatch(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        if not self.allowed_roles:
            raise ImproperlyConfigured(f"{type(self).__name__} must set allowed_roles.")
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not can_act_as(request.user, *self.allowed_roles):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)
