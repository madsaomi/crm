"""Reference data the rest of the CRM points at: branches, rooms, directions, levels, textbooks."""

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.models import AuditedModel, unique_among_not_archived


class Branch(AuditedModel):
    name = models.CharField(_("name"), max_length=100)
    address = models.CharField(_("address"), max_length=255, blank=True)
    staff = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        verbose_name=_("staff"),
        related_name="branches",
        blank=True,
        help_text=_("Staff who work at this branch."),
    )

    # Staff assignments are part of the branch's history (read by the history
    # inherited from AuditedModel; see simple_history ``m2m_fields``).
    _history_m2m_fields = ["staff"]

    create_title = _("New branch")

    class Meta(AuditedModel.Meta):
        verbose_name = _("branch")
        verbose_name_plural = _("branches")
        ordering = ["name"]
        constraints = [
            unique_among_not_archived(
                "name",
                name="uniq_branch_name_not_archived",
                message=_("A branch with this name already exists."),
            ),
        ]

    def __str__(self) -> str:
        return self.name


class Room(AuditedModel):
    branch = models.ForeignKey(
        Branch, verbose_name=_("branch"), on_delete=models.PROTECT, related_name="rooms"
    )
    name = models.CharField(_("name"), max_length=50)
    capacity = models.PositiveSmallIntegerField(
        _("capacity"), validators=[MinValueValidator(1)], help_text=_("Number of seats.")
    )

    create_title = _("New room")

    class Meta(AuditedModel.Meta):
        verbose_name = _("room")
        verbose_name_plural = _("rooms")
        ordering = ["branch__name", "name"]
        constraints = [
            unique_among_not_archived(
                "branch",
                "name",
                name="uniq_room_name_per_branch_not_archived",
                message=_("This branch already has a room with this name."),
            ),
            models.CheckConstraint(
                condition=models.Q(capacity__gt=0), name="room_capacity_positive"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.branch} · {self.name}"


class Direction(AuditedModel):
    """A field of study: IELTS, Kids English, SAT, Maths, ..."""

    name = models.CharField(_("name"), max_length=100)

    create_title = _("New direction")

    class Meta(AuditedModel.Meta):
        verbose_name = _("direction")
        verbose_name_plural = _("directions")
        ordering = ["name"]
        constraints = [
            unique_among_not_archived(
                "name",
                name="uniq_direction_name_not_archived",
                message=_("A direction with this name already exists."),
            ),
        ]

    def __str__(self) -> str:
        return self.name


class Level(AuditedModel):
    direction = models.ForeignKey(
        Direction, verbose_name=_("direction"), on_delete=models.PROTECT, related_name="levels"
    )
    name = models.CharField(_("name"), max_length=100)
    order = models.PositiveSmallIntegerField(
        _("order"), default=0, help_text=_("Lower numbers come first.")
    )

    create_title = _("New level")

    class Meta(AuditedModel.Meta):
        verbose_name = _("level")
        verbose_name_plural = _("levels")
        ordering = ["direction__name", "order", "name"]
        constraints = [
            unique_among_not_archived(
                "direction",
                "name",
                name="uniq_level_name_per_direction_not_archived",
                message=_("This direction already has a level with this name."),
            ),
        ]

    def __str__(self) -> str:
        return f"{self.direction} · {self.name}"


class Textbook(AuditedModel):
    name = models.CharField(_("name"), max_length=150)
    direction = models.ForeignKey(
        Direction,
        verbose_name=_("direction"),
        on_delete=models.PROTECT,
        related_name="textbooks",
        null=True,
        blank=True,
    )

    create_title = _("New textbook")

    class Meta(AuditedModel.Meta):
        verbose_name = _("textbook")
        verbose_name_plural = _("textbooks")
        ordering = ["name"]
        constraints = [
            unique_among_not_archived(
                "name",
                name="uniq_textbook_name_not_archived",
                message=_("A textbook with this name already exists."),
            ),
        ]

    def __str__(self) -> str:
        return self.name
