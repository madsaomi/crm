"""Applications (the waiting list, SPEC §5.3) and their test results.

An application is one student's request for one direction, with the
preferences that decide which group fits (level, branch, days and time, each
"strictly" or "desirable") and the results of the placement test. The status
moves from "new" through "tested" and "waiting" to "enrolled", or ends as
"declined" / "postponed"; the last two keep the reason, and a postponed one
also the date to call back after.

New students are created with the usual student form first (Q-18): an
application always has a student. One application is about one direction
(Q-19); two directions are two applications.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.urls import reverse
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from apps.catalog.models import Branch, Direction, Level
from apps.core.models import AuditedModel
from apps.groups.models import Enrollment
from apps.groups.weekdays import ALL_DAYS, days_label
from apps.students.models import Student


class ApplicationStatus(models.TextChoices):
    """Where the application is; archiving is a separate mistake."""

    NEW = "new", _("New")
    TESTED = "tested", _("Tested")
    WAITING = "waiting", _("Waiting for a group")
    ENROLLED = "enrolled", _("Enrolled")
    DECLINED = "declined", _("Declined")
    POSTPONED = "postponed", _("Postponed")


# The statuses the list shows by default: still being worked on.
ACTIVE_STATUSES = (ApplicationStatus.NEW, ApplicationStatus.TESTED, ApplicationStatus.WAITING)


def _days_in_history(mask: int | None) -> str:
    return days_label(mask) if mask else ""


class Application(AuditedModel):
    """A student's request for a group of one direction (SPEC §5.3).

    ``level`` is optional but must belong to ``direction``. ``days`` is the
    same 7-bit weekday mask as a group has (``apps.groups.weekdays``);
    ``time_from`` / ``time_to`` bound the preferred start time. Each
    preference is either strict (the group must match) or desirable (a
    mismatch is only marked); ``matching`` uses them to pick groups.

    Created and changed through ``apps.waitlist.services``; enrolling from the
    application sets ``status`` to "enrolled" and keeps the enrollment.
    """

    # ASSUMPTION(Q-18): an application always has a student; new students are
    # created with the usual student form first.
    student = models.ForeignKey(
        Student, verbose_name=_("student"), on_delete=models.PROTECT, related_name="applications"
    )
    # ASSUMPTION(Q-19): one application is about one direction.
    direction = models.ForeignKey(
        Direction,
        verbose_name=_("direction"),
        on_delete=models.PROTECT,
        related_name="applications",
    )
    level = models.ForeignKey(
        Level,
        verbose_name=_("level"),
        on_delete=models.PROTECT,
        related_name="applications",
        null=True,
        blank=True,
    )
    branch = models.ForeignKey(
        Branch,
        verbose_name=_("branch"),
        on_delete=models.PROTECT,
        related_name="applications",
        null=True,
        blank=True,
    )
    branch_strict = models.BooleanField(
        _("branch is strict"),
        default=False,
        help_text=_("Otherwise another branch is only marked."),
    )
    days = models.PositiveSmallIntegerField(
        _("days"),
        null=True,
        blank=True,
        help_text=_("Preferred days of the week (a bit per day, Monday first)."),
    )
    days_strict = models.BooleanField(
        _("days are strict"), default=False, help_text=_("Otherwise other days are only marked.")
    )
    time_from = models.TimeField(_("time from"), null=True, blank=True)
    time_to = models.TimeField(_("time to"), null=True, blank=True)
    time_strict = models.BooleanField(
        _("time is strict"), default=False, help_text=_("Otherwise another time is only marked.")
    )
    constraints = models.TextField(
        _("constraints"), blank=True, help_text=_("E.g. “with a brother”, “busy on Saturday”.")
    )
    status = models.CharField(
        _("status"), max_length=20, choices=ApplicationStatus.choices, default=ApplicationStatus.NEW
    )
    status_reason = models.CharField(
        _("reason"),
        max_length=200,
        blank=True,
        help_text=_("Required for “Declined” and “Postponed”."),
    )
    contact_after = models.DateField(
        _("contact after"), null=True, blank=True, help_text=_("Required for “Postponed”.")
    )
    enrollment = models.ForeignKey(
        Enrollment,
        verbose_name=_("enrollment"),
        on_delete=models.PROTECT,
        related_name="applications",
        null=True,
        blank=True,
    )

    history_formatters = {"days": _days_in_history}

    create_title = _("New application")

    class Meta(AuditedModel.Meta):
        verbose_name = _("application")
        verbose_name_plural = _("applications")
        ordering = ["-created_at", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(days__isnull=True) | models.Q(days__gte=1, days__lte=ALL_DAYS),
                name="application_days_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(time_from__isnull=True)
                | models.Q(time_to__isnull=True)
                | models.Q(time_to__gt=models.F("time_from")),
                name="application_times_ordered",
            ),
            models.CheckConstraint(
                condition=~models.Q(
                    status__in=[ApplicationStatus.DECLINED, ApplicationStatus.POSTPONED]
                )
                | ~models.Q(status_reason=""),
                name="application_reason_required",
            ),
            models.CheckConstraint(
                condition=~models.Q(status=ApplicationStatus.POSTPONED)
                | models.Q(contact_after__isnull=False),
                name="application_postponed_contact_after",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.student} · {self.direction_level_label}"

    def get_absolute_url(self) -> str:
        return reverse("waitlist:application_detail", args=[self.pk])

    # --- derived values -----------------------------------------------------

    @property
    def is_active(self) -> bool:
        return self.status in ACTIVE_STATUSES

    @property
    def is_enrolled(self) -> bool:
        return self.status == ApplicationStatus.ENROLLED

    @property
    def direction_level_label(self) -> str:
        """``IELTS · Pre`` (the level is optional)."""
        if self.level_id is None:
            return str(self.direction)
        return f"{self.direction} · {self.level}"

    @property
    def days_label(self) -> str:
        return days_label(self.days) if self.days else ""

    @property
    def time_label(self) -> str:
        """``09:00–12:00``, ``from 09:00``, ``to 12:00`` or ``""``."""
        if self.time_from and self.time_to:
            return f"{self.time_from:%H:%M}–{self.time_to:%H:%M}"
        if self.time_from:
            return gettext("from %(time)s") % {"time": f"{self.time_from:%H:%M}"}
        if self.time_to:
            return gettext("to %(time)s") % {"time": f"{self.time_to:%H:%M}"}
        return ""

    def _strict_suffix(self, strict: bool) -> str:
        return gettext(" (strictly)") if strict else ""

    @property
    def preferences_label(self) -> str:
        """A short summary for the list: branch, days and time with strict marks."""
        parts = []
        if self.branch_id:
            parts.append(f"{self.branch}{self._strict_suffix(self.branch_strict)}")
        if self.days:
            parts.append(f"{self.days_label}{self._strict_suffix(self.days_strict)}")
        if self.time_label:
            parts.append(f"{self.time_label}{self._strict_suffix(self.time_strict)}")
        return " · ".join(parts) or "—"

    @property
    def scores_label(self) -> str:
        """``Grammar 16/50, Speaking 8/10`` (scores are prefetched where listed)."""
        return ", ".join(str(score) for score in self.scores.all()) or "—"

    # --- validation ---------------------------------------------------------

    def clean(self) -> None:
        super().clean()
        self.status_reason = (self.status_reason or "").strip()
        self.constraints = (self.constraints or "").strip()
        errors: dict[str, str] = {}
        if self.direction_id and self.level_id and self.level.direction_id != self.direction_id:
            errors["level"] = gettext("This level belongs to another direction.")
        if self.days is not None and not 1 <= self.days <= ALL_DAYS:
            errors["days"] = gettext("Tick at least one day.")
        if self.time_from and self.time_to and self.time_to <= self.time_from:
            errors["time_to"] = gettext("The time cannot end before it starts.")
        # A reason belongs to a refusal or a postponement; a stated call-back
        # date belongs to a postponement. Moving on drops the stale facts.
        if self.status not in (ApplicationStatus.DECLINED, ApplicationStatus.POSTPONED):
            self.status_reason = ""
        elif not self.status_reason:
            errors["status_reason"] = gettext("Say why the application is declined or postponed.")
        if self.status != ApplicationStatus.POSTPONED:
            self.contact_after = None
        elif self.contact_after is None:
            errors["contact_after"] = gettext("Say when to contact the student again.")
        if self.enrollment_id and self.student_id and self.enrollment.student_id != self.student_id:
            errors["enrollment"] = gettext("The enrollment belongs to another student.")
        if self.status != ApplicationStatus.ENROLLED:
            self.enrollment = None
        if self.status == ApplicationStatus.ENROLLED and self.enrollment_id is None:
            errors["status"] = gettext(
                "Enroll the student from the application to mark it enrolled."
            )
        if errors:
            raise ValidationError(errors)


class TestScore(AuditedModel):
    """One result of the placement test: ``Grammar 16/50`` (SPEC §5.3)."""

    __test__ = False  # a Django model, not a pytest test class

    application = models.ForeignKey(
        Application,
        verbose_name=_("application"),
        on_delete=models.PROTECT,
        related_name="scores",
    )
    name = models.CharField(_("test"), max_length=50, help_text=_("E.g. Grammar, Speaking, Math."))
    score = models.PositiveIntegerField(
        _("score"), validators=[MinValueValidator(0)], help_text=_("Points earned.")
    )
    max_score = models.PositiveIntegerField(
        _("maximum score"), validators=[MinValueValidator(1)], help_text=_("Points possible.")
    )

    class Meta(AuditedModel.Meta):
        verbose_name = _("test result")
        verbose_name_plural = _("test results")
        ordering = ["pk"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(max_score__gte=models.F("score")),
                name="test_score_within_maximum",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name} {self.score}/{self.max_score}"

    def clean(self) -> None:
        super().clean()
        self.name = (self.name or "").strip()
        errors: dict[str, str] = {}
        if not self.name:
            errors["name"] = gettext("Name the test.")
        if self.max_score is not None and self.score is not None and self.max_score < self.score:
            errors["max_score"] = gettext("The maximum cannot be less than the score.")
        if errors:
            raise ValidationError(errors)
