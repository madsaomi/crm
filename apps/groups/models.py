"""Study groups (SPEC §5.4), the schedule-overlap rule (SPEC §5.9) and
enrollments of students in groups (SPEC §5.5)."""

from __future__ import annotations

import datetime

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.urls import reverse
from django.utils.translation import gettext, pgettext_lazy
from django.utils.translation import gettext_lazy as _

from apps.accounts.roles import Role, user_role
from apps.catalog.models import Direction, Level, Room, Textbook
from apps.core.models import ArchivableQuerySet, AuditedModel, NotArchivedManager
from apps.core.money import format_sum
from apps.students.models import Student

from .weekdays import ALL_DAYS, Weekday, days_label

DEFAULT_DURATION_MINUTES = 90
MINUTES_PER_DAY = 24 * 60


class GroupStatus(models.TextChoices):
    """Where the course is; separate from archiving (a mistake is archived)."""

    RECRUITING = "recruiting", _("Recruiting")
    ACTIVE = "active", _("In progress")
    FINISHED = "finished", _("Finished")


class Group(AuditedModel):
    """A group of students with one teacher, room and weekly time slot.

    The name is never typed: it is derived from teacher, level, days and time
    (``"Aysulu · Kids 5-6 · MWF 09:00"``). An individual lesson is a group
    with one seat. ``clean()`` (forms) and ``restore()`` refuse a room or a
    teacher booked twice at the same time (``schedule_conflicts``).
    """

    direction = models.ForeignKey(
        Direction, verbose_name=_("direction"), on_delete=models.PROTECT, related_name="groups"
    )
    level = models.ForeignKey(
        Level, verbose_name=_("level"), on_delete=models.PROTECT, related_name="groups"
    )
    textbook = models.ForeignKey(
        Textbook,
        verbose_name=_("textbook"),
        on_delete=models.PROTECT,
        related_name="groups",
        null=True,
        blank=True,
    )
    teacher = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("teacher"),
        on_delete=models.PROTECT,
        related_name="taught_groups",
    )
    room = models.ForeignKey(
        Room, verbose_name=_("room"), on_delete=models.PROTECT, related_name="groups"
    )
    weekdays = models.PositiveSmallIntegerField(
        _("days"), help_text=_("Days of the week (a bit per day, Monday first).")
    )
    start_time = models.TimeField(_("start time"))
    duration_minutes = models.PositiveSmallIntegerField(
        _("duration, minutes"),
        default=DEFAULT_DURATION_MINUTES,
        validators=[MinValueValidator(1), MaxValueValidator(MINUTES_PER_DAY)],
    )
    start_date = models.DateField(_("course start"))
    end_date = models.DateField(_("course end"), null=True, blank=True)
    capacity = models.PositiveSmallIntegerField(
        _("seats"),
        blank=True,
        validators=[MinValueValidator(1)],
        help_text=_("Leave empty to use the room's capacity. 1 for an individual lesson."),
    )
    monthly_price = models.PositiveIntegerField(
        _("price per month, UZS"), help_text=_("Whole sums, e.g. 690 000.")
    )
    status = models.CharField(
        _("status"), max_length=20, choices=GroupStatus.choices, default=GroupStatus.RECRUITING
    )
    responsible_manager = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("responsible manager"),
        on_delete=models.PROTECT,
        related_name="managed_groups",
        null=True,
        blank=True,
    )
    note = models.TextField(_("note"), blank=True)

    history_formatters = {"weekdays": days_label, "monthly_price": format_sum}

    class Meta(AuditedModel.Meta):
        verbose_name = _("group")
        verbose_name_plural = _("groups")
        ordering = ["start_time", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(weekdays__gte=1, weekdays__lte=ALL_DAYS), name="group_weekdays_valid"
            ),
            models.CheckConstraint(condition=Q(capacity__gt=0), name="group_capacity_positive"),
            models.CheckConstraint(
                condition=Q(duration_minutes__gt=0), name="group_duration_positive"
            ),
            models.CheckConstraint(
                condition=Q(end_date__isnull=True) | Q(end_date__gte=F("start_date")),
                name="group_dates_ordered",
            ),
        ]

    def __str__(self) -> str:
        return self.name

    def get_absolute_url(self) -> str:
        return reverse("groups:group_detail", args=[self.pk])

    # --- derived values -----------------------------------------------------

    @property
    def name(self) -> str:
        """``Aysulu · Kids 5-6 · MWF 09:00``: teacher · level · days and time."""
        return " · ".join((_short_name(self.teacher), self.level.name, self.slot_label))

    @property
    def days_label(self) -> str:
        return days_label(self.weekdays)

    @property
    def slot_label(self) -> str:
        """``MWF 09:00``."""
        return f"{self.days_label} {self.start_time:%H:%M}"

    @property
    def end_time(self) -> datetime.time:
        minutes = _minutes(self.start_time) + self.duration_minutes
        return datetime.time(minutes // 60 % 24, minutes % 60)

    @property
    def monthly_price_display(self) -> str:
        return format_sum(self.monthly_price)

    @property
    def is_finished(self) -> bool:
        return self.status == GroupStatus.FINISHED

    def enrollment_refusal(self, *, enrolled: int) -> str | None:
        """Why the group takes no new students with ``enrolled`` of them, or ``None``."""
        if self.is_archived:
            return gettext("The group is in the archive.")
        if self.is_finished:
            return gettext("The group has finished.")
        if enrolled >= self.capacity:
            return gettext("The group is full: no free seats.")
        return None

    def next_lesson_on_or_after(self, day: datetime.date) -> datetime.date | None:
        """The first lesson day on or after ``day`` within the course dates; ``None``
        when the course is over by then (or has no days)."""
        day = max(day, self.start_date)
        for offset in range(len(Weekday)):
            candidate = day + datetime.timedelta(days=offset)
            if self.end_date is not None and candidate > self.end_date:
                return None
            if self.weekdays & (1 << candidate.weekday()):
                return candidate
        return None

    # --- validation ---------------------------------------------------------

    def clean(self) -> None:
        super().clean()
        if self.room_id is not None and self.capacity is None:
            self.capacity = self.room.capacity
        errors = self._field_errors()
        if errors:
            raise ValidationError(errors)
        self.validate_schedule()

    def validate_restore(self) -> None:
        self.validate_schedule()

    def validate_schedule(self) -> None:
        """``ValidationError`` naming each group that books the same room or
        teacher at an overlapping time; a finished group books nothing."""
        errors: dict[str, list[str]] = {}
        for other in self.schedule_conflicts():
            if other.room_id == self.room_id:
                errors.setdefault("room", []).append(
                    gettext("The room is taken at this time by group “%(group)s”.")
                    % {"group": other}
                )
            if other.teacher_id == self.teacher_id:
                errors.setdefault("teacher", []).append(
                    gettext("The teacher has group “%(group)s” at this time.") % {"group": other}
                )
        if errors:
            raise ValidationError(errors)

    def schedule_conflicts(self) -> list[Group]:
        """Groups (not archived, not finished) sharing this room or teacher on a
        common weekday, at an overlapping time, within overlapping course dates.

        Days and dates are compared in the database; times in Python, on the
        few candidates left (time arithmetic is not portable across databases).
        """
        if self.status == GroupStatus.FINISHED or self.is_archived or not self._has_slot():
            return []
        candidates = (
            Group.objects.exclude(status=GroupStatus.FINISHED)
            .filter(Q(room_id=self.room_id) | Q(teacher_id=self.teacher_id))
            .annotate(shared_days=F("weekdays").bitand(self.weekdays))
            .filter(shared_days__gt=0)
            .filter(Q(end_date__isnull=True) | Q(end_date__gte=self.start_date))
            .select_related("teacher", "level")
            .order_by("start_time", "pk")
        )
        if self.pk is not None:
            candidates = candidates.exclude(pk=self.pk)
        if self.end_date is not None:
            candidates = candidates.filter(start_date__lte=self.end_date)
        return [other for other in candidates if self._overlaps_in_time(other)]

    def _has_slot(self) -> bool:
        return None not in (
            self.room_id,
            self.teacher_id,
            self.weekdays or None,
            self.start_time,
            self.duration_minutes,
            self.start_date,
        )

    def _overlaps_in_time(self, other: Group) -> bool:
        start, other_start = _minutes(self.start_time), _minutes(other.start_time)
        return start < other_start + other.duration_minutes and other_start < (
            start + self.duration_minutes
        )

    def _field_errors(self) -> dict[str, str]:
        errors: dict[str, str] = {}
        if self.level_id and self.direction_id and self.level.direction_id != self.direction_id:
            errors["level"] = gettext("This level belongs to another direction.")
        if self.room_id and self.capacity and self.capacity > self.room.capacity:
            errors["capacity"] = gettext("The room has only %(capacity)s seats.") % {
                "capacity": self.room.capacity
            }
        if self.teacher_id and user_role(self.teacher) != Role.TEACHER:
            errors["teacher"] = gettext("Choose a staff member with the teacher role.")
        if self.responsible_manager_id and user_role(self.responsible_manager) != Role.MANAGER:
            errors["responsible_manager"] = gettext("Choose a staff member with the manager role.")
        if self.start_date and self.end_date and self.end_date < self.start_date:
            errors["end_date"] = gettext("The course cannot end before it starts.")
        if (
            self.start_time
            and self.duration_minutes
            and _minutes(self.start_time) + self.duration_minutes > MINUTES_PER_DAY
        ):
            errors["duration_minutes"] = gettext("A lesson must end on the same day.")
        return errors


def _minutes(value: datetime.time) -> int:
    return value.hour * 60 + value.minute


def _short_name(user) -> str:
    """How the timetable names a teacher: first name, else full name, else login."""
    return user.first_name or user.get_full_name() or user.username


class EnrollmentStatus(models.TextChoices):
    ACTIVE = "active", pgettext_lazy("enrollment status", "Active")
    TRANSFERRED = "transferred", pgettext_lazy("enrollment status", "Transferred")
    LEFT = "left", pgettext_lazy("enrollment status", "Left")


class EnrollmentQuerySet(ArchivableQuerySet):
    def active(self) -> EnrollmentQuerySet:
        """Enrollments the student currently studies under (they hold a seat):
        status "active" and not archived, also when called on ``all_objects``."""
        return self.filter(status=EnrollmentStatus.ACTIVE, archived_at__isnull=True)


def _transferred_from_label(previous: Enrollment) -> str:
    """How the history names the enrollment a transfer came from: student and
    first lesson only, never the other group (it may be another teacher's)."""
    return f"{previous.student} · {previous.start_date:%d.%m.%Y}"


class Enrollment(AuditedModel):
    """A student studying in a group, from their first lesson (SPEC §5.5).

    Created, transferred and closed only through ``apps.groups.services``
    (``enroll`` / ``transfer`` / ``leave``), which lock the group so its seats
    cannot be over-booked. A transfer closes this row (status
    ``transferred``) and starts a new one pointing back here
    (``transferred_from``); the contract number normally carries over.

    Rules: one active enrollment of a student per group (a constraint); the
    first lesson lies within the course dates; an active contract number
    belongs to one student (``clean``; a student's transfer chain reuses it).
    """

    student = models.ForeignKey(
        Student, verbose_name=_("student"), on_delete=models.PROTECT, related_name="enrollments"
    )
    group = models.ForeignKey(
        Group, verbose_name=_("group"), on_delete=models.PROTECT, related_name="enrollments"
    )
    contract_number = models.CharField(
        _("contract number"), max_length=30, help_text=_("E.g. LS5-598.")
    )
    start_date = models.DateField(
        _("first lesson"), help_text=_("The date of the student's first lesson in the group.")
    )
    end_date = models.DateField(_("last day"), null=True, blank=True)
    status = models.CharField(
        _("status"),
        max_length=20,
        choices=EnrollmentStatus.choices,
        default=EnrollmentStatus.ACTIVE,
    )
    left_reason = models.TextField(_("reason for leaving"), blank=True)
    transferred_from = models.ForeignKey(
        "self",
        verbose_name=_("transferred from"),
        on_delete=models.PROTECT,
        related_name="transfers",
        null=True,
        blank=True,
    )
    textbook_given = models.BooleanField(_("textbook given"), default=False)

    objects = NotArchivedManager.from_queryset(EnrollmentQuerySet)()
    all_objects = models.Manager.from_queryset(EnrollmentQuerySet)()

    history_formatters = {"transferred_from": _transferred_from_label}

    class Meta(AuditedModel.Meta):
        verbose_name = _("enrollment")
        verbose_name_plural = _("enrollments")
        ordering = ["start_date", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["student", "group"],
                condition=Q(status=EnrollmentStatus.ACTIVE, archived_at__isnull=True),
                name="enrollment_one_active_per_group",
                violation_error_message=_("The student already studies in this group."),
            ),
            models.CheckConstraint(
                condition=Q(end_date__isnull=True) | Q(end_date__gte=F("start_date")),
                name="enrollment_dates_ordered",
            ),
            models.CheckConstraint(
                condition=~Q(status=EnrollmentStatus.LEFT) | ~Q(left_reason=""),
                name="enrollment_left_has_reason",
            ),
        ]

    def __str__(self) -> str:
        # Both links are loaded with the row wherever enrollments are listed
        # (and by the history's bulk load), so this costs no extra queries there.
        return f"{self.student} · {self.group}"

    @property
    def is_active(self) -> bool:
        return self.status == EnrollmentStatus.ACTIVE

    def clean(self) -> None:
        super().clean()
        self.contract_number = self.contract_number.strip().upper()
        errors: dict[str, str] = {}
        if self.group_id is not None and self.start_date is not None:
            errors.update(self._course_date_errors())
        if self.end_date and self.start_date and self.end_date < self.start_date:
            errors["end_date"] = gettext("The last day cannot be before the first lesson.")
        if self.status == EnrollmentStatus.LEFT and not self.left_reason.strip():
            errors["left_reason"] = gettext("Say why the student left.")
        holder = self.other_contract_holder()
        if holder is not None:
            errors["contract_number"] = gettext(
                "Contract %(number)s belongs to another student: %(student)s."
            ) % {"number": self.contract_number, "student": holder}
        if errors:
            raise ValidationError(errors)

    def other_contract_holder(self) -> Student | None:
        """Another student with an active enrollment under this contract number.

        Not a database constraint: the same student's transfer chain (and only
        it) may reuse a number. Two managers typing the same new number for two
        students at the same instant could both pass; the number is typed from
        a paper contract, so this is accepted.
        """
        if not self.contract_number or not self.is_active:
            return None
        clash = (
            Enrollment.objects.active()
            .filter(contract_number__iexact=self.contract_number)
            .exclude(student_id=self.student_id)
            .select_related("student")
            .first()
        )
        return clash.student if clash is not None else None

    def _course_date_errors(self) -> dict[str, str]:
        group = self.group
        if self.start_date < group.start_date:
            return {
                "start_date": gettext("The course starts on %(date)s.")
                % {"date": f"{group.start_date:%d.%m.%Y}"}
            }
        if group.end_date is not None and self.start_date > group.end_date:
            return {
                "start_date": gettext("The course ends on %(date)s.")
                % {"date": f"{group.end_date:%d.%m.%Y}"}
            }
        return {}
