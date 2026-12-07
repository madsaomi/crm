"""Catch-up screens (SPEC §5.7): the queue of absences, assigning a catch-up,
the catch-up list, marking the result, cancelling, archiving and restoring.

Every screen shares ``CatchUpSection``: administrators, managers and
supporters open them (``policy.READ_ROLES``); a teacher gets a 403 on every
one, an anonymous visitor the sign-in page. Creating, marking and cancelling
are for administrators and supporters (``WRITE_ROLES``, ASSUMPTION(Q-20) — a
manager only reads); restoring an archived catch-up is for administrators.
Changes go through ``services``.

The screens live in ``screens/`` (``queue``, ``list_view``, ``forms``,
``actions``, ``base``); this module keeps their names importable as
``catchups.views``.
"""

from .screens.actions import (
    CatchUpArchiveView,
    CatchUpRestoreView,
    MarkDoneView,
    MarkNoShowView,
    MarkResultView,
)
from .screens.base import CatchUpSection
from .screens.forms import (
    CancelCatchUpView,
    CatchUpCreateView,
    CatchUpFormView,
    CatchUpUpdateView,
)
from .screens.list_view import CatchUpListView
from .screens.queue import AssignView, QueueView

__all__ = [
    "AssignView",
    "CancelCatchUpView",
    "CatchUpArchiveView",
    "CatchUpCreateView",
    "CatchUpFormView",
    "CatchUpListView",
    "CatchUpRestoreView",
    "CatchUpSection",
    "CatchUpUpdateView",
    "MarkDoneView",
    "MarkNoShowView",
    "MarkResultView",
    "QueueView",
]
