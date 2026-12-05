from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class EventKind(models.TextChoices):
    LOGIN = "login", _("Signed in")
    LOGOUT = "logout", _("Signed out")
    LOGIN_FAILED = "login_failed", _("Failed sign-in")
    LOCKED = "locked", _("Sign-in locked")
    PASSWORD_CHANGED = "password_changed", _("Password changed")
    EXPORT = "export", _("Exported")
    VIEW = "view", _("Viewed")


class AppendOnlyQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise TypeError("Audit events are append-only.")

    def delete(self):
        raise TypeError("Audit events are append-only.")

    def bulk_update(self, objs, fields, batch_size=None):
        raise TypeError("Audit events are append-only.")

    def bulk_create(self, objs, *args, **kwargs):
        if args or kwargs.get("update_conflicts"):
            raise TypeError("Audit events are append-only.")
        return super().bulk_create(objs, **kwargs)


class AuditEvent(models.Model):
    # ASSUMPTION(Q-25): retain events indefinitely.
    at = models.DateTimeField(_("When"), default=timezone.now, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("Staff member"),
        on_delete=models.PROTECT,
        null=True,
        related_name="+",
    )
    username_tried = models.CharField(_("Username"), max_length=150, blank=True)
    kind = models.CharField(_("Action"), max_length=16, choices=EventKind.choices)
    ip = models.GenericIPAddressField(null=True)
    target = models.CharField(_("Record"), max_length=255, blank=True)
    details = models.JSONField(_("Details"), default=dict, blank=True)

    objects = AppendOnlyQuerySet.as_manager()

    class Meta:
        base_manager_name = "objects"
        verbose_name = _("Audit event")
        verbose_name_plural = _("Audit events")
        ordering = ("-at", "-pk")
        indexes = [models.Index(fields=["-at", "-id"])]

    def __str__(self) -> str:
        return self.get_kind_display()

    def save(self, *args, force_insert=False, force_update=False, update_fields=None, **kwargs):
        if args or not self._state.adding or force_update or update_fields is not None:
            raise TypeError("Audit events are append-only.")
        return super().save(force_insert=True, **kwargs)

    def delete(self, *args, **kwargs):
        raise TypeError("Audit events are append-only.")


class LoginGuard(models.Model):
    """A row to serialize credential checks for the same normalized username."""

    key = models.CharField(max_length=64, unique=True, editable=False)
    failed_at = models.JSONField(default=list)
    locked_until = models.DateTimeField(null=True)

    def __str__(self) -> str:
        return self.key
