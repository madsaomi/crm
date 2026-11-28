"""Guard: staff assignments must be written from the branch side.

``Branch`` records staff changes in its history (``_history_m2m_fields``).
django-simple-history only handles changes made through the forward side
(``branch.staff.add(user)``); a reverse write (``user.branches.set(...)``)
would crash deep inside it. This turns that into a clear error up front.
"""

from django.db.models.signals import m2m_changed
from django.dispatch import receiver

from .models import Branch


class ReverseStaffWriteError(RuntimeError):
    pass


@receiver(m2m_changed, sender=Branch.staff.through, dispatch_uid="catalog_branch_staff_forward")
def refuse_reverse_staff_writes(sender, instance, action, reverse, **kwargs) -> None:
    if reverse and action.startswith("pre_"):
        raise ReverseStaffWriteError(
            "Change staff branches with apps.catalog.services.set_staff_branches() "
            "or branch.staff.add()/remove(), not user.branches.*"
        )
