"""Students, their phone contacts and families (SPEC §5.2)."""

from __future__ import annotations

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.urls import reverse
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from apps.core.models import AuditedModel

from . import phones

MAX_GRADE = 11


class OccupationType(models.TextChoices):
    SCHOOL = "school", _("School pupil")
    UNIVERSITY = "university", _("University student")
    WORK = "work", _("Works")
    OTHER = "other", _("Other")


class Source(models.TextChoices):
    """Where the student heard about the centre."""

    INSTAGRAM = "instagram", "Instagram"
    TELEGRAM = "telegram", "Telegram"
    FRIENDS = "friends", _("Friends or relatives")
    WALK_IN = "walk_in", _("Walked in")
    OTHER = "other", _("Other")


class ContactKind(models.TextChoices):
    OWN = "own", _("Own")
    MOTHER = "mother", _("Mother")
    FATHER = "father", _("Father")
    BROTHER = "brother", _("Brother")
    SISTER = "sister", _("Sister")
    OTHER = "other", _("Other")


# The order in which a student's numbers are tried: the student, the parents,
# then the rest by kind (``Student.primary_contact``).
_CALL_ORDER = {ContactKind.OWN: 0, ContactKind.MOTHER: 1, ContactKind.FATHER: 2}
_OTHER_RANK = 3


class Family(AuditedModel):
    """Students of one family (siblings); the basis of the family discount."""

    name = models.CharField(
        _("name"), max_length=100, blank=True, help_text=_("E.g. the parents' surname.")
    )
    note = models.TextField(_("note"), blank=True)

    class Meta(AuditedModel.Meta):
        verbose_name = _("family")
        verbose_name_plural = _("families")
        ordering = ["name", "pk"]

    def __str__(self) -> str:
        return self.name or gettext("Family #%(pk)s") % {"pk": self.pk}


class Student(AuditedModel):
    last_name = models.CharField(_("last name"), max_length=100)
    first_name = models.CharField(_("first name"), max_length=100)
    middle_name = models.CharField(_("middle name"), max_length=100, blank=True)
    birth_date = models.DateField(_("date of birth"), null=True, blank=True)
    occupation_type = models.CharField(
        _("occupation"),
        max_length=20,
        choices=OccupationType.choices,
        default=OccupationType.SCHOOL,
    )
    institution = models.CharField(
        _("school or university"),
        max_length=150,
        blank=True,
        help_text=_("As people say it, e.g. “37 school”, “KSU”."),
    )
    grade = models.PositiveSmallIntegerField(
        _("grade / year"),
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(MAX_GRADE)],
        help_text=_("School grade or university year."),
    )
    studied_before = models.BooleanField(
        _("Studied at the centre before"),
        default=False,
        help_text=_("A returning student does not need a trial lesson."),
    )
    source = models.CharField(
        _("how they found us"), max_length=20, choices=Source.choices, blank=True
    )
    family = models.ForeignKey(
        Family,
        verbose_name=_("family"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="students",
    )
    note = models.TextField(_("note"), blank=True)

    create_title = _("New student")

    class Meta(AuditedModel.Meta):
        verbose_name = _("student")
        verbose_name_plural = _("students")
        ordering = ["last_name", "first_name", "pk"]

    def __str__(self) -> str:
        return self.full_name

    def get_absolute_url(self) -> str:
        return reverse("students:student_detail", args=[self.pk])

    @property
    def full_name(self) -> str:
        return " ".join(
            part for part in (self.last_name, self.first_name, self.middle_name) if part
        )

    @property
    def grade_label(self) -> str:
        """``8 grade`` / ``2 year`` depending on where the student studies; ``""`` if unknown."""
        if self.grade is None:
            return ""
        if self.occupation_type == OccupationType.UNIVERSITY:
            return gettext("year %(grade)s") % {"grade": self.grade}
        return gettext("grade %(grade)s") % {"grade": self.grade}

    @property
    def study_summary(self) -> str:
        """``37 school, grade 8`` — the "school or university, grade / year" column."""
        parts = [part for part in (self.institution, self.grade_label) if part]
        if not parts and self.occupation_type in (OccupationType.WORK, OccupationType.OTHER):
            parts = [self.get_occupation_type_display()]
        return ", ".join(parts)

    def siblings(self) -> models.QuerySet[Student]:
        """Other students of the same family (not archived)."""
        if self.family_id is None:
            return Student.objects.none()
        return Student.objects.filter(family_id=self.family_id).exclude(pk=self.pk)

    @property
    def primary_contact(self) -> Contact | None:
        """The number to call first: the student's own, then mother, father,
        then the rest by kind; ``None`` without contacts.

        Reads ``contacts`` as they are (prefetched lists are reused), so a list
        may call it for every row without extra queries.
        """
        return min(
            self.contacts.all(),
            key=lambda contact: (
                _CALL_ORDER.get(contact.kind, _OTHER_RANK),
                contact.kind,
                contact.pk,
            ),
            default=None,
        )


class Contact(AuditedModel):
    """A phone number of the student or a relative.

    The phone is stored normalised (``apps.students.phones``) and is
    deliberately not unique: siblings share their mother's number.
    """

    student = models.ForeignKey(
        Student, verbose_name=_("student"), on_delete=models.PROTECT, related_name="contacts"
    )
    kind = models.CharField(
        _("whose"), max_length=20, choices=ContactKind.choices, default=ContactKind.OWN
    )
    kind_label = models.CharField(
        _("who exactly"),
        max_length=50,
        blank=True,
        help_text=_("For “other”: grandmother, aunt, wife…"),
    )
    phone = models.CharField(
        _("phone"), max_length=20, validators=[phones.validate_phone], db_index=True
    )

    # Shown on the student's card, so the history need not repeat the student.
    history_hidden_fields = ("student",)
    history_formatters = {"phone": phones.format_phone}

    class Meta(AuditedModel.Meta):
        verbose_name = _("contact")
        verbose_name_plural = _("contacts")
        ordering = ["pk"]

    def __str__(self) -> str:
        return f"{self.who}: {self.phone_display}"

    def save(self, *args, **kwargs) -> None:
        self.phone = phones.normalize_phone(self.phone)
        super().save(*args, **kwargs)

    def clean(self) -> None:
        super().clean()
        if self.kind != ContactKind.OTHER:
            self.kind_label = ""
        elif not self.kind_label.strip():
            raise ValidationError({"kind_label": _("Say whose number this is.")})

    @property
    def who(self) -> str:
        if self.kind == ContactKind.OTHER and self.kind_label:
            return self.kind_label
        return self.get_kind_display()

    @property
    def phone_display(self) -> str:
        return phones.format_phone(self.phone)

    @property
    def phone_uri(self) -> str:
        return phones.phone_uri(self.phone)


class StudentImport(models.Model):
    """An uploaded Excel sheet between the preview and the import (task 31).

    Keeps the sheet's text and the chosen column mapping, so the preview can
    be redrawn and the import run without uploading again. The rows are
    cleared once imported; the counts stay as a record of what happened.
    """

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("uploaded by"),
        on_delete=models.PROTECT,
        related_name="+",
    )
    created_at = models.DateTimeField(_("uploaded at"), auto_now_add=True)
    file_name = models.CharField(_("file"), max_length=255)
    header = models.JSONField(default=list)
    rows = models.JSONField(default=list)
    mapping = models.JSONField(default=list)
    imported_at = models.DateTimeField(_("imported at"), null=True, blank=True)
    imported_count = models.PositiveIntegerField(default=0)
    skipped_count = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = _("student import")
        verbose_name_plural = _("student imports")
        ordering = ["-created_at", "-pk"]

    def __str__(self) -> str:
        return self.file_name

    def get_absolute_url(self) -> str:
        return reverse("students:student_import_preview", args=[self.pk])
