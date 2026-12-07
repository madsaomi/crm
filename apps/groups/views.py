"""Group screens: list with filters, card, add / edit, and the enrollment
pages nested under a group (enroll, transfer, mark as left).

A top-level section ("Groups" in the header). Administrators and managers
change groups and enroll students; supporters read them; teachers read and
comment on their own groups only (``policy.visible_groups`` is the
section's ``scope_queryset``, so another teacher's group is a 404 on every
screen). The enrollment pages call ``services``, which lock the group so a
full group cannot be over-booked.

The screens live in ``screens/`` (``groups``, ``enrollments``, ``base``);
this module keeps their names importable as ``groups.views``.
"""

from .screens.base import GroupSection
from .screens.enrollments import (
    EnrollmentChildMixin,
    EnrollmentDetailView,
    EnrollView,
    GroupChildFormView,
    LeaveView,
    StudentEnrollPickView,
    TransferView,
)
from .screens.groups import (
    GroupArchiveView,
    GroupCreateView,
    GroupDetailView,
    GroupFormMixin,
    GroupListView,
    GroupRestoreView,
    GroupUpdateView,
)

__all__ = [
    "EnrollmentChildMixin",
    "EnrollmentDetailView",
    "EnrollView",
    "GroupArchiveView",
    "GroupChildFormView",
    "GroupCreateView",
    "GroupDetailView",
    "GroupFormMixin",
    "GroupListView",
    "GroupRestoreView",
    "GroupSection",
    "GroupUpdateView",
    "LeaveView",
    "StudentEnrollPickView",
    "TransferView",
]
