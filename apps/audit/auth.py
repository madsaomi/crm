from datetime import timedelta
from hashlib import sha256

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from .events import record_event, username_text
from .models import EventKind, LoginGuard


def login_key(username: str) -> str:
    user_model = get_user_model()
    normalized = user_model.normalize_username(username_text(username).strip())
    return sha256(normalized.encode()).hexdigest()


class LockoutBackend(ModelBackend):
    """Use the same guard for CRM and Django admin sign-ins."""

    @transaction.atomic
    def authenticate(self, request, username=None, password=None, **kwargs):
        user_model = get_user_model()
        if username is None:
            username = kwargs.get(user_model.USERNAME_FIELD)
        if username is None or password is None:
            return None

        state, _ = LoginGuard.objects.select_for_update().get_or_create(key=login_key(username))
        now = timezone.now()
        if state.locked_until and state.locked_until > now:
            # Django stops trying backends on PermissionDenied and still emits login_failed.
            raise PermissionDenied
        user = super().authenticate(request, username=username, password=password)
        if user is not None:
            if state.locked_until:
                state.locked_until = None
                state.save(update_fields=["locked_until"])
            return user

        window = timedelta(minutes=settings.LOGIN_LOCK_MINUTES)
        since = (now - window).timestamp()
        state.failed_at = [ts for ts in state.failed_at if ts > since] + [now.timestamp()]
        if len(state.failed_at) >= settings.LOGIN_FAIL_LIMIT:
            state.failed_at = []
            state.locked_until = now + window
            actor = user_model.objects.filter(username=username_text(username)).first()
            record_event(
                EventKind.LOCKED,
                request,
                user=actor,
                username=username_text(username),
                details={"locked_until": state.locked_until.isoformat()},
            )
        state.save(update_fields=["failed_at", "locked_until"])
        return None


def unlock(username: str, locked_until) -> bool:
    return bool(
        LoginGuard.objects.filter(
            key=login_key(username), locked_until=locked_until, locked_until__gt=timezone.now()
        ).update(failed_at=[], locked_until=None)
    )
