"""Catch-up lessons for missed classes (SPEC §5.7).

An absence («not present» / «excused» from the attendance sheet, task 06)
goes into a queue; a supporter schedules a catch-up for it — a date, a time
and a room — and later records the result. A catch-up can also be scheduled
for a student who has no absences (a student falling behind): then ``reason``
says why.

A catch-up «holds» each absence it was scheduled for until it is cancelled
(``status == CANCELLED``) or archived; only then does the absence return to
the queue. The rule «at most one live catch-up per absence» is not a database
constraint (``missed`` is a many-to-many), so ``apps.catchups.services``
enforces it under a lock on the absence's rows.

Rows are created and changed only by ``apps.catchups.services``.
"""

from __future__ import annotations

import datetime

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.translation import gettext, pgettext_lazy
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import User
from apps.attendance.models import Attendance
from apps.catalog.models import Room
from apps.core.models import AuditedModel
from apps.groups.models import Enrollment
from apps.groups.timespans import MINUTES_PER_DAY, minutes_of
from apps.students.models import Student

DEFAULT_DURATION_MINUTES = 60


class CatchUpStatus(models.TextChoices):
    """Where the catch-up is. Cancelling is a domain state (a reason is kept
    in ``cancel_reason``); archiving is the usual «a row entered by mistake»."""

    # A context of its own: «Cancelled» here agrees with «отработка» (feminine)
    # and must not reuse the billing/contracts «Cancelled» («Отменено»).
    PLANNED = "planned", pgettext_lazy("catch-up status", "Planned")
    DONE = "done", pgettext_lazy("catch-up status", "Done")
    NO_SHOW = "no_show", pgettext_lazy("catch-up status", "Student did not come")
    CANCELLED = "cancelled", pgettext_lazy("catch-up status", "Cancelled")


class CatchUp(AuditedModel):
    """A make-up lesson of one student (SPEC §5.7).

    ``missed`` lists the absences it makes up for; it is empty for a student
    falling behind, and then ``reason`` is required. ``enrollment`` is
    optional and, when set, names the group the absences came from (a
    behind student has none); it is derived by the services from ``missed``,
    never typed by hand. A catch-up occupies a room and its supporter's time,
    which ``services`` checks against groups, bookings and other catch-ups.
    """

    student = models.ForeignKey(
        Student, verbose_name=_("student"), on_delete=models.PROTECT, related_name="catchups"
    )
    enrollment = models.ForeignKey(
        Enrollment,
        verbose_name=_("enrollment"),
        on_delete=models.PROTECT,
        related_name="catchups",
        null=True,
        blank=True,
    )
    missed = models.ManyToManyField(
        Attendance,
        verbose_name=_("missed lessons"),
        related_name="catchups",
        blank=True,
        help_text=_("The «not present» / «excused» marks this catch-up makes up for."),
    )
    supporter = models.ForeignKey(
        User, verbose_name=_("supporter"), on_delete=models.PROTECT, related_name="catchups"
    )
    date = models.DateField(_("date"))
    start_time = models.TimeField(_("start time"))
    duration_minutes = models.PositiveSmallIntegerField(
        _("duration, minutes"),
        default=DEFAULT_DURATION_MINUTES,
        validators=[MinValueValidator(1), MaxValueValidator(MINUTES_PER_DAY)],
    )
    room = models.ForeignKey(
        Room, verbose_name=_("room"), on_delete=models.PROTECT, related_name="catchups"
    )
    status = models.CharField(
        _("status"), max_length=20, choices=CatchUpStatus.choices, default=CatchUpStatus.PLANNED
    )
    note = models.TextField(_("note"), blank=True)
    # Why a student falling behind (with no missed marks) needs the catch-up.
    reason = models.TextField(_("reason"), blank=True)
    # Why the catch-up was cancelled (required once it is).
    cancel_reason = models.CharField(_("reason for cancelling"), max_length=200, blank=True)

    class Meta(AuditedModel.Meta):
        verbose_name = _("catch-up")
        verbose_name_plural = _("catch-ups")
        ordering = ["date", "start_time", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(duration_minutes__gt=0),
                name="catchup_duration_positive",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.date:%d.%m.%Y} {self.start_time:%H:%M} · {self.student}"

    @property
    def start_minute(self) -> int:
        """Minutes after midnight the catch-up starts (for overlap checks)."""
        return minutes_of(self.start_time)

    @property
    def end_minute(self) -> int:
        """Minutes after midnight the catch-up ends (up to 1440)."""
        return self.start_minute + self.duration_minutes

    @property
    def end_time(self) -> datetime.time:
        minutes = self.end_minute
        return datetime.time(minutes // 60 % 24, minutes % 60)

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.enrollment_id and self.student_id and self.enrollment.student_id != self.student_id:
            errors["enrollment"] = gettext("The enrollment belongs to another student.")
        if self.status == CatchUpStatus.CANCELLED:
            if not (self.cancel_reason or "").strip():
                errors["cancel_reason"] = gettext("Say why the catch-up is cancelled.")
        elif self.cancel_reason:
            self.cancel_reason = ""
        if (
            self.start_time
            and self.duration_minutes
            and minutes_of(self.start_time) + self.duration_minutes > MINUTES_PER_DAY
        ):
            errors["duration_minutes"] = gettext("A catch-up must end on the same day.")
        if errors:
            raise ValidationError(errors)
