"""Which browser tab made a change, so that tab can skip redrawing what it already shows.

Every htmx request carries ``X-CRM-Client`` (a random id per tab, static/js/realtime.js).
The current request is the one simple_history's middleware already keeps for the
history rows; the id is sent along with the change notice and the tab that made the
write ignores the notice for the fragment it just updated itself. It is never trusted
for anything else: access is still checked on every refresh.
"""

import re

from simple_history.models import HistoricalRecords

_VALID = re.compile(r"[A-Za-z0-9-]{8,64}")


def current_origin() -> str:
    request = getattr(HistoricalRecords.context, "request", None)
    value = request.headers.get("X-CRM-Client", "") if request is not None else ""
    return value if _VALID.fullmatch(value) else ""
