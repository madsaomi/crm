"""What other apps may do after a student is enrolled, without this app
importing them.

``EnrollView`` calls every registered listener once ``services.enroll``
succeeded, inside the form's transaction. The waitlist uses it to mark the
application the enrollment came from as «Enrolled» (its own service does the
work); the groups app knows nothing about applications.

A listener that raises rolls the enrollment back: the enrollment and the
record it was started from then stay consistent. Listeners run inside the
transaction of ``services.enroll`` and while the enrollment, its student and
its group are still locked; they must not wait for or lock those rows again.
Listeners must be cheap and must not prompt the user (there is no screen).
"""

from __future__ import annotations

from collections.abc import Callable

from django.dispatch import Signal
from django.http import HttpRequest

from .models import Enrollment

EnrollmentListener = Callable[[HttpRequest, Enrollment], None]

_listeners: list[EnrollmentListener] = []
# Receivers return an additional invalidation topic for the enrollment's batch.
enrollment_topics = Signal()


def register_enrollment_listener(listener: EnrollmentListener) -> None:
    """Add ``listener``; registering the same function twice is a no-op."""
    if listener not in _listeners:
        _listeners.append(listener)


def notify_enrolled(request: HttpRequest, enrollment: Enrollment) -> None:
    """Tell every listener about the new ``enrollment``."""
    for listener in _listeners:
        listener(request, enrollment)
