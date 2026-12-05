"""Lessons and student attendance (SPEC §5.6, §5.4.1, §5.8)."""

from __future__ import annotations

import datetime

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Case, F, Q, When
from django.utils.translation import gettext, pgettext_lazy
from django.utils.translation import gettext_lazy as _

from apps.core.models import (
    ArchivableQuerySet,
    AuditedModel,
    NotArchivedManager,
    unique_among_not_archived,
)
from apps.core.months import out_of_range_message, supported
from apps.groups.models import DEFAULT_DURATION_MINUTES, Enrollment, Group
from apps.groups.timespans import MINUTES_PER_DAY


class LessonStatus(models.TextChoices):
    PLANNED = "planned", pgettext_lazy("lesson status", "Planned")
    CANCELLED = "cancelled", pgettext_lazy("lesson status", "Cancelled")
    RESCHEDULED = "rescheduled", pgettext_lazy("lesson status", "Rescheduled")


# Which status a lesson may move to from each status (``services._transition``
# enforces it; the sheet offers only these actions).
LESSON_TRANSITIONS: dict[str, frozenset[str]] = {
    LessonStatus.PLANNED: frozenset({LessonStatus.CANCELLED, LessonStatus.RESCHEDULED}),
    LessonStatus.RESCHEDULED: frozenset(
        {LessonStatus.PLANNED, LessonStatus.CANCELLED, LessonStatus.RESCHEDULED}
    ),
    LessonStatus.CANCELLED: frozenset({LessonStatus.PLANNED}),
}


def effective_date_expr(prefix: str = "") -> Case:
    """SQL expression for the day a lesson takes place (a rescheduled lesson:
    the day it moved to). ``prefix`` reaches the lesson from another model
    (``"lesson__"`` from an attendance mark)."""
    return Case(
        When(
            Q(**{prefix + "status": LessonStatus.RESCHEDULED})
            & Q(**{prefix + "rescheduled_to_date__isnull": False}),
            then=F(prefix + "rescheduled_to_date"),
        ),
        default=F(prefix + "date"),
    )


def effective_time_expr(prefix: str = "") -> Case:
    """SQL expression for the time a lesson takes place; ``prefix`` as in the date one."""
    return Case(
        When(
            Q(**{prefix + "status": LessonStatus.RESCHEDULED})
            & Q(**{prefix + "rescheduled_to_time__isnull": False}),
            then=F(prefix + "rescheduled_to_time"),
        ),
        default=F(prefix + "start_time"),
    )


class LessonQuerySet(ArchivableQuerySet):
    def with_effective_date(self) -> LessonQuerySet:
        """Annotate ``effective_on``: the day the lesson takes place (a
        rescheduled lesson: the day it moved to)."""
        return self.annotate(effective_on=effective_date_expr())

    def with_effective_time(self) -> LessonQuerySet:
        """Annotate ``effective_at``: the time the lesson takes place."""
        return self.annotate(effective_at=effective_time_expr())

    def for_month(self, year: int, month: int) -> LessonQuerySet:
        """Lessons that take place in ``(year, month)``, by their actual date,
        in the order they take place (actual date, then actual time, as
        ``billing.assign_billability`` ranks them). The attendance sheet and
        the card regions use this one definition of «the lessons of a month»."""
        first = datetime.date(year, month, 1)
        next_first = datetime.date(year + month // 12, month % 12 + 1, 1)
        return (
            self.with_effective_date()
            .with_effective_time()
            .filter(effective_on__gte=first, effective_on__lt=next_first)
            .order_by("effective_on", "effective_at", "pk")
        )


class Lesson(AuditedModel):
    """A single scheduled lesson of a group on a specific date.

    Lessons are generated per month (``open_month``) from the group's
    weekdays and course dates. An individual lesson can be cancelled or
    rescheduled to another date/time.
    """

    group = models.ForeignKey(
        Group, verbose_name=_("group"), on_delete=models.PROTECT, related_name="lessons"
    )
    date = models.DateField(_("date"))
    start_time = models.TimeField(_("start time"))
    duration_minutes = models.PositiveSmallIntegerField(
        _("duration, minutes"),
        default=DEFAULT_DURATION_MINUTES,
        validators=[MinValueValidator(1), MaxValueValidator(MINUTES_PER_DAY)],
    )
    status = models.CharField(
        _("status"), max_length=20, choices=LessonStatus.choices, default=LessonStatus.PLANNED
    )
    rescheduled_to_date = models.DateField(_("rescheduled to date"), null=True, blank=True)
    rescheduled_to_time = models.TimeField(_("rescheduled to time"), null=True, blank=True)
    # The first day of the month the lesson is billed in (set by ``open_month``;
    # a rescheduled lesson keeps it, Q-05).
    billing_month = models.DateField(_("billing month"))
    # Set only by ``apps.attendance.billing.assign_billability``.
    is_billable = models.BooleanField(_("billable"), default=True)

    objects = NotArchivedManager.from_queryset(LessonQuerySet)()
    all_objects = models.Manager.from_queryset(LessonQuerySet)()

    class Meta(AuditedModel.Meta):
        verbose_name = _("lesson")
        verbose_name_plural = _("lessons")
        ordering = ["date", "start_time", "pk"]
        indexes = [
            # A month of a group is read on every charge, attendance sheet and
            # billable-flag change; the FK index alone leaves all its years.
            models.Index(fields=["group", "billing_month"], name="lesson_group_month_idx"),
        ]
        constraints = [
            unique_among_not_archived(
                "group",
                "date",
                name="lesson_unique_group_date",
                message=_("A lesson for this group on this date already exists."),
            ),
            models.CheckConstraint(
                condition=Q(duration_minutes__gt=0), name="lesson_duration_positive"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.effective_date:%d.%m.%Y} {self.effective_time:%H:%M}"

    @property
    def effective_date(self) -> datetime.date:
        if self.status == LessonStatus.RESCHEDULED and self.rescheduled_to_date:
            return self.rescheduled_to_date
        return self.date

    @property
    def effective_time(self) -> datetime.time:
        if self.status == LessonStatus.RESCHEDULED and self.rescheduled_to_time:
            return self.rescheduled_to_time
        return self.start_time

    @property
    def allowed_statuses(self) -> frozenset[str]:
        """Statuses this lesson may move to now (``LESSON_TRANSITIONS``)."""
        return LESSON_TRANSITIONS[self.status]

    @property
    def accepts_attendance(self) -> bool:
        return not self.is_archived and self.status != LessonStatus.CANCELLED

    def clean(self) -> None:
        super().clean()
        if self.status == LessonStatus.RESCHEDULED:
            if not self.rescheduled_to_date:
                raise ValidationError(
                    {"rescheduled_to_date": gettext("Specify the new date for the lesson.")}
                )
            same_date = self.rescheduled_to_date == self.date
            same_time = (
                self.rescheduled_to_time is None or self.rescheduled_to_time == self.start_time
            )
            if same_date and same_time:
                raise ValidationError(
                    {"rescheduled_to_date": gettext("Choose a new date or time for the lesson.")}
                )
            self._validate_new_date(self.rescheduled_to_date)
        else:
            self.rescheduled_to_date = None
            self.rescheduled_to_time = None

    def _validate_new_date(self, day: datetime.date) -> None:
        """A lesson moves only within the CRM's years and its group's course dates."""
        if not supported(day):
            raise ValidationError({"rescheduled_to_date": out_of_range_message()})
        group = self.group
        if day < group.start_date or (group.end_date is not None and day > group.end_date):
            end = f"{group.end_date:%d.%m.%Y}" if group.end_date else "…"
            raise ValidationError(
                {
                    "rescheduled_to_date": gettext("The course runs %(start)s – %(end)s.")
                    % {"start": f"{group.start_date:%d.%m.%Y}", "end": end}
                }
            )


def enrollment_covers(enrollment: Enrollment, day: datetime.date) -> bool:
    """Whether the student studied in the group on ``day``: the enrollment is
    not archived and ``day`` lies between its first lesson and last day.

    ASSUMPTION(Q-07): attendance is marked only within these dates; the sheet
    shows other cells empty and inactive, and ``set_attendance`` refuses them.
    """
    if enrollment.is_archived or day < enrollment.start_date:
        return False
    return enrollment.end_date is None or day <= enrollment.end_date


class AttendanceStatus(models.TextChoices):
    PRESENT = "present", pgettext_lazy("attendance status", "Present")
    ABSENT = "absent", pgettext_lazy("attendance status", "Absent")
    EXCUSED = "excused", pgettext_lazy("attendance status", "Excused")


class Attendance(AuditedModel):
    """Attendance mark for one student enrollment at one lesson."""

    lesson = models.ForeignKey(
        Lesson, verbose_name=_("lesson"), on_delete=models.PROTECT, related_name="attendances"
    )
    enrollment = models.ForeignKey(
        Enrollment,
        verbose_name=_("enrollment"),
        on_delete=models.PROTECT,
        related_name="attendances",
    )
    status = models.CharField(_("status"), max_length=20, choices=AttendanceStatus.choices)
    note = models.CharField(_("note"), max_length=200, blank=True)

    class Meta(AuditedModel.Meta):
        verbose_name = _("attendance")
        verbose_name_plural = _("attendances")
        ordering = ["lesson__date", "pk"]
        constraints = [
            unique_among_not_archived(
                "lesson",
                "enrollment",
                name="attendance_unique_lesson_enrollment",
                message=_("Attendance for this student at this lesson is already marked."),
            )
        ]

    def __str__(self) -> str:
        return f"{self.lesson} · {self.get_status_display()}"

    def clean(self) -> None:
        super().clean()
        if (
            self.lesson_id
            and self.enrollment_id
            and self.lesson.group_id != self.enrollment.group_id
        ):
            raise ValidationError(
                {"enrollment": gettext("The enrollment belongs to another group.")}
            )
