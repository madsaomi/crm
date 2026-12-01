"""The note for an attendance mark made up by a catch-up (Q-21).

The attendance sheet asks for it through ``apps.attendance.annotations``, so
``attendance`` never imports this app; ``CatchUpsConfig.ready`` registers the
function. A mark whose catch-up was recorded «done» shows «Worked off 05.12»
in its cell, for everyone who can open the sheet (a teacher too: the note
carries no supporter name or other data).
"""

from __future__ import annotations

from collections.abc import Iterable

from django.utils.translation import gettext as _

from .models import CatchUp, CatchUpStatus


def mark_catchup_note(mark_ids: Iterable[int]) -> dict[int, str]:
    """«Worked off DD.MM» for each mark a done (and not archived) catch-up
    makes up for; one query for the whole sheet."""
    ids = list(mark_ids)
    if not ids:
        return {}
    rows = CatchUp.objects.filter(status=CatchUpStatus.DONE, missed__in=ids).values_list(
        "missed", "date"
    )
    return {mark_id: _("Worked off %(date)s") % {"date": f"{date:%d.%m}"} for mark_id, date in rows}
