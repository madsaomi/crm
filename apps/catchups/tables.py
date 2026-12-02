"""Row actions shared by the catch-up list and the student card region.

One set of ``RowAction`` objects serves both: the list's ``get_row_actions``
returns them whole (the view filters by role and per-row visibility), and
``actions_for`` narrows them for the card region.
"""

from __future__ import annotations

from django.utils.translation import gettext_lazy as _

from apps.ui.listing import Access, RowAction

from . import links
from .models import CatchUp, CatchUpStatus

Action = tuple[RowAction, str]

# A live catch-up (not archived, not cancelled) that may still be acted on.
_CANCELLABLE = (CatchUpStatus.PLANNED, CatchUpStatus.NO_SHOW, CatchUpStatus.DONE)


MARK_DONE = RowAction(
    label=CatchUpStatus.DONE.label,
    url_for=lambda c: links.mark_done_url(c.pk),
    method="post",
    versioned=True,
    visible=lambda c, _u: not c.is_archived and c.status == CatchUpStatus.PLANNED,
)

EDIT = RowAction(
    label=_("Edit"),
    url_for=lambda c: links.update_url(c.pk),
    visible=lambda c, _u: not c.is_archived and c.status == CatchUpStatus.PLANNED,
)

MARK_NO_SHOW = RowAction(
    label=CatchUpStatus.NO_SHOW.label,
    url_for=lambda c: links.mark_no_show_url(c.pk),
    method="post",
    versioned=True,
    visible=lambda c, _u: not c.is_archived and c.status == CatchUpStatus.PLANNED,
)

CANCEL = RowAction(
    label=_("Cancel"),
    url_for=lambda c: links.cancel_url(c.pk),
    modal=True,
    visible=lambda c, _u: not c.is_archived and c.status in _CANCELLABLE,
)

ARCHIVE = RowAction(
    label=_("Archive"),
    url_for=lambda c: links.archive_url(c.pk),
    method="post",
    style="btn btn-danger",
    confirm=_("Move this catch-up to the archive?"),
    visible=lambda c, _u: not c.is_archived,
)

RESTORE = RowAction(
    label=_("Restore"),
    url_for=lambda c: links.restore_url(c.pk),
    method="post",
    requires=Access.RESTORE,
    visible=lambda c, _u: c.is_archived,
)

ALL_ACTIONS = (EDIT, MARK_DONE, MARK_NO_SHOW, CANCEL, ARCHIVE, RESTORE)


def actions_for(catchup: CatchUp, *, can_change: bool, can_restore: bool) -> list[Action]:
    """The ``(RowAction, url)`` pairs the reader may take on ``catchup`` (for
    ``components/row_actions.html``)."""
    granted = {Access.WRITE: can_change, Access.RESTORE: can_restore}
    result: list[Action] = []
    for action in ALL_ACTIONS:
        if action.visible(catchup, None) and granted.get(action.requires, True):
            result.append((action, action.url(catchup)))
    return result
