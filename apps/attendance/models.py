"""Lessons and student attendance (SPEC §5.6, §5.4.1, §5.8)."""

from __future__ import annotations

import datetime

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext, pgettext_lazy
from django.utils.translation import gettext_lazy as _

from apps.core.models import AuditedModel, unique_among_not_archived
from apps.groups.models import DEFAULT_DURATION_MINUTES, Enrollment, Group
from apps.groups.timespans import MINUTES_PER_DAY


class LessonStatus(models.TextChoices):
    PLANNED = "planned", pgettext_lazy("lesson status", "Planned")
    CANCELLED = "cancelled", pgettext_lazy("lesson status", "Cancelled")
    RESCHEDULED = "rescheduled", pgettext_lazy("lesson status", "Rescheduled")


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
    billing_month = models.DateField(_("billing month"), null=True, blank=True)
    # ASSUMPTION(Q-04): all scheduled dates in a month are created so teachers
    # can mark attendance on every class day; up to 12 per billing month are
    # billable (SPEC §5.8).
    is_billable = models.BooleanField(_("billable"), default=True)

    class Meta(AuditedModel.Meta):
        verbose_name = _("lesson")
        verbose_name_plural = _("lessons")
        ordering = ["date", "start_time", "pk"]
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
        return f"{self.date:%d.%m.%Y} {self.effective_time:%H:%M}"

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
        else:
            self.rescheduled_to_date = None
            self.rescheduled_to_time = None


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
