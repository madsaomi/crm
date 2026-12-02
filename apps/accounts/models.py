from django.contrib.auth.models import AbstractUser, UserManager
from django.db import models
from django.utils.translation import gettext_lazy as _
from simple_history.models import HistoricalRecords

from .roles import Role


class StaffUserManager(UserManager):
    def create_superuser(self, username, email=None, password=None, **extra_fields):
        extra_fields.setdefault("role", Role.ADMIN)
        return super().create_superuser(username, email, password, **extra_fields)


class User(AbstractUser):
    """A staff member who signs in to the CRM.

    New accounts default to the least-privileged role (teacher); an
    administrator raises it explicitly. Staff who leave are deactivated
    (``is_active = False``), never deleted, so their names stay on the history
    rows they wrote.
    """

    role = models.CharField(_("role"), max_length=20, choices=Role.choices, default=Role.TEACHER)
    phone = models.CharField(_("phone"), max_length=32, blank=True)
    # The branches a person works at are ``user.branches``, declared on
    # ``catalog.Branch.staff`` so accounts does not depend on catalog.

    # Never copy password hashes into history; last_login would flood it.
    history = HistoricalRecords(excluded_fields=["password", "last_login"])

    objects = StaffUserManager()

    create_title = _("New staff member")

    class Meta:
        verbose_name = _("staff member")
        verbose_name_plural = _("staff")

    def __str__(self) -> str:
        return self.get_full_name() or self.username
