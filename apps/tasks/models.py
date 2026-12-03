"""Staff reminders and the log of conversations with students and parents."""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.models import AuditedModel
from apps.groups.models import Group
from apps.students.models import Student
from apps.waitlist.models import Application


class TaskStatus(models.TextChoices):
    OPEN = "open", _("Open")
    DONE = "done", _("Done")


class Task(AuditedModel):
    title = models.CharField(_("title"), max_length=200)
    description = models.TextField(_("description"), blank=True)
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("assignee"),
        on_delete=models.PROTECT,
        related_name="assigned_tasks",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("created by"),
        on_delete=models.PROTECT,
        editable=False,
        related_name="created_tasks",
    )
    due_date = models.DateField(_("due date"))
    due_time = models.TimeField(_("due time"), blank=True, null=True)
    status = models.CharField(
        _("status"), max_length=4, choices=TaskStatus.choices, default=TaskStatus.OPEN
    )
    result = models.TextField(_("result"), blank=True)
    done_at = models.DateTimeField(_("completed at"), null=True, blank=True, editable=False)
    done_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("completed by"),
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        editable=False,
        related_name="+",
    )
    student = models.ForeignKey(
        Student,
        verbose_name=_("student"),
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="tasks",
    )
    group = models.ForeignKey(
        Group,
        verbose_name=_("group"),
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="tasks",
    )
    application = models.ForeignKey(
        Application,
        verbose_name=_("application"),
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="tasks",
    )

    create_title = _("New task")

    class Meta(AuditedModel.Meta):
        verbose_name = _("task")
        verbose_name_plural = _("tasks")
        ordering = ["due_date", "due_time", "pk"]
        indexes = [models.Index(fields=["assignee", "status", "due_date"])]
        constraints = [
            models.CheckConstraint(
                condition=Q(student__isnull=True, group__isnull=True)
                | Q(student__isnull=True, application__isnull=True)
                | Q(group__isnull=True, application__isnull=True),
                name="task_at_most_one_link",
                violation_error_message=_("Choose at most one related record."),
            ),
            models.CheckConstraint(
                condition=~Q(status=TaskStatus.DONE) | ~Q(result=""),
                name="task_done_has_result",
            ),
        ]

    def clean(self):
        super().clean()
        self.title = self.title.strip()
        if not self.title:
            raise ValidationError({"title": _("Enter a task title.")})
        if self.status == TaskStatus.DONE and not self.result.strip():
            raise ValidationError({"result": _("Describe the result before completing the task.")})

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse("tasks:task_detail", args=[self.pk])


class InteractionKind(models.TextChoices):
    CALL = "call", _("Call")
    MESSAGE = "message", _("Message")
    MEETING = "meeting", _("Meeting")
    OTHER = "other", _("Other")


class InteractionDirection(models.TextChoices):
    IN = "in", _("Incoming")
    OUT = "out", _("Outgoing")


class Interaction(AuditedModel):
    student = models.ForeignKey(
        Student, verbose_name=_("student"), on_delete=models.PROTECT, related_name="interactions"
    )
    application = models.ForeignKey(
        Application,
        verbose_name=_("application"),
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="interactions",
    )
    kind = models.CharField(_("interaction type"), max_length=7, choices=InteractionKind.choices)
    direction = models.CharField(
        _("interaction direction"), max_length=3, choices=InteractionDirection.choices
    )
    at = models.DateTimeField(_("interaction time"), default=timezone.now)
    summary = models.TextField(_("summary"))
    next_step = models.TextField(_("next step"), blank=True)
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("author"),
        on_delete=models.PROTECT,
        related_name="interactions",
    )

    class Meta(AuditedModel.Meta):
        verbose_name = _("interaction")
        verbose_name_plural = _("interactions")
        ordering = ["-at", "-pk"]

    def clean(self):
        super().clean()
        if not self.summary.strip():
            raise ValidationError({"summary": _("Describe the interaction.")})
        if self.application_id and self.application.student_id != self.student_id:
            raise ValidationError({"application": _("The application belongs to another student.")})

    def __str__(self):
        return self.summary
