from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.dispatch import receiver

from apps.ui.signals import list_exported, record_viewed

from .events import record_event, username_text
from .models import EventKind


@receiver(user_logged_in)
def log_login(sender, request, user, **kwargs):
    record_event(EventKind.LOGIN, request, user=user)


@receiver(user_logged_out)
def log_logout(sender, request, user, **kwargs):
    if user is not None:
        record_event(EventKind.LOGOUT, request, user=user)


@receiver(user_login_failed)
def log_failed_login(sender, credentials, request, **kwargs):
    user_model = get_user_model()
    username = username_text(credentials.get(user_model.USERNAME_FIELD))
    user = user_model.objects.filter(username=username).first() if username else None
    record_event(EventKind.LOGIN_FAILED, request, user=user, username=username)


@receiver(record_viewed)
def log_view(sender, request, record, **kwargs):
    record_event(
        EventKind.VIEW,
        request,
        user=request.user,
        target=str(record),
        details={"section": record._meta.label_lower, "pk": record.pk},
    )


@receiver(list_exported)
def log_export(sender, request, section, filters, filter_display, row_count, **kwargs):
    record_event(
        EventKind.EXPORT,
        request,
        user=request.user,
        target=section,
        details={
            "section": section,
            "filters": filters,
            "filter_display": filter_display,
            "row_count": row_count,
        },
    )
