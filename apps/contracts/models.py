"""Contracts of students (SPEC §5.10): the number, its status and the scan.

A contract belongs to a student and is tied to the number already kept on the
student's enrollments: every enrollment with ``contract_number`` N is covered
by the student's contract with number N (a transfer keeps the number, so the
same contract stays in force). No PDF is generated yet (Q-01): the manager
writes the paper contract, records it here and uploads the signed scan.

The scan is not public: it is stored under ``MEDIA_ROOT/contracts/<student
id>/`` and served only by ``apps.contracts.views.ContractScanView`` to
administrators and managers. Rows are created and changed only by
``apps.contracts.services``; a cancelled contract is archived with a reason
and an administrator can restore it.
"""

from __future__ import annotations

import os

from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator
from django.db import models
from django.urls import reverse
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from apps.core.models import ArchivedWithReason, unique_among_not_archived
from apps.students.models import Student

# A scan of a signed paper contract: PDF or a photo of it.
SCAN_EXTENSIONS = ("pdf", "jpg", "jpeg", "png")
MAX_SCAN_BYTES = 10 * 1024 * 1024


# What a file of each allowed type starts with: the extension alone proves nothing.
SCAN_SIGNATURES = {
    "pdf": (b"%PDF-",),
    "jpg": (b"\xff\xd8\xff",),
    "jpeg": (b"\xff\xd8\xff",),
    "png": (b"\x89PNG\r\n\x1a\n",),
}


def _is_new_upload(scan) -> bool:
    """Whether ``scan`` is a file just uploaded, not one already stored.

    A stored file is not touched by validation: it may be missing from the
    disk, and it was checked when it was uploaded.
    """
    return bool(scan) and not getattr(scan, "_committed", True)


def validate_scan_size(scan) -> None:
    """Refuse a new scan over ``MAX_SCAN_BYTES`` (10 MB): checked in the form and the model."""
    if _is_new_upload(scan) and scan.size > MAX_SCAN_BYTES:
        raise ValidationError(_("The scan is larger than 10 MB."))


def validate_scan_content(scan) -> None:
    """Refuse a new scan whose first bytes do not match its extension (a PDF
    starts with ``%PDF-``, a JPEG and a PNG with their own signatures)."""
    if not _is_new_upload(scan):
        return
    extension = os.path.splitext(scan.name)[1].lower().lstrip(".")
    signatures = SCAN_SIGNATURES.get(extension)
    if signatures is None:  # the extension validator refuses it
        return
    file = scan.file
    file.seek(0)
    head = file.read(max(len(signature) for signature in signatures))
    file.seek(0)
    if not head.startswith(signatures):
        raise ValidationError(_("The file is not what its extension says."))


def contract_scan_path(instance: Contract, filename: str) -> str:
    """``contracts/<student id>/<file name>``: the scan never leaves its student's folder."""
    return f"contracts/{instance.student_id}/{os.path.basename(filename)}"


def _scan_name(scan) -> str:
    """The history shows the scan by its file name, never by its storage path."""
    name = getattr(scan, "name", scan)  # a FieldFile on the row, a plain path in a version
    return os.path.basename(name) if name else "—"


class ContractStatus(models.TextChoices):
    """Where the paper contract is (SPEC §5.10); archiving is a separate mistake."""

    FORMED = "formed", _("Formed")
    SIGNED = "signed", _("Signed")
    TERMINATED = "terminated", _("Terminated")


class Contract(ArchivedWithReason):
    """One contract of a student, identified by its number (SPEC §5.10).

    ``signed_on`` is required once the contract is signed, ``terminated_on``
    once it is terminated. ``scan`` is the photo or PDF of the signed paper
    (optional, up to 10 MB). A number belongs to one student among live rows
    (``unique_among_not_archived``); the same student's transfer chain reuses
    it, because the number is what links a contract to its enrollments.
    """

    student = models.ForeignKey(
        Student, verbose_name=_("student"), on_delete=models.PROTECT, related_name="contracts"
    )
    number = models.CharField(_("contract number"), max_length=30, help_text=_("E.g. LS5-598."))
    status = models.CharField(
        _("status"), max_length=20, choices=ContractStatus.choices, default=ContractStatus.FORMED
    )
    signed_on = models.DateField(_("signed on"), null=True, blank=True)
    terminated_on = models.DateField(_("terminated on"), null=True, blank=True)
    comment = models.CharField(_("comment"), max_length=200, blank=True)
    scan = models.FileField(
        _("scan"),
        upload_to=contract_scan_path,
        blank=True,
        validators=[
            FileExtensionValidator(SCAN_EXTENSIONS),
            validate_scan_size,
            validate_scan_content,
        ],
        help_text=_("A PDF, JPG or PNG file, up to 10 MB."),
    )

    history_formatters = {"scan": _scan_name}

    class Meta(ArchivedWithReason.Meta):
        verbose_name = _("contract")
        verbose_name_plural = _("contracts")
        ordering = ["number", "pk"]
        constraints = [
            unique_among_not_archived(
                "student",
                "number",
                name="contract_one_per_student_number",
                message=_("The student already has a contract with this number."),
            ),
        ]

    def __str__(self) -> str:
        return f"{self.number} · {self.get_status_display()}"

    def get_absolute_url(self) -> str:
        return reverse("contracts:contract_detail", args=[self.pk])

    @property
    def is_signed(self) -> bool:
        return self.status == ContractStatus.SIGNED

    def clean(self) -> None:
        super().clean()
        self.number = (self.number or "").strip().upper()
        self.comment = (self.comment or "").strip()
        # A date that does not fit the status is dropped, not kept as a stale
        # fact: only a signed (or later terminated) contract has a signing date.
        if self.status == ContractStatus.FORMED:
            self.signed_on = None
        if self.status != ContractStatus.TERMINATED:
            self.terminated_on = None
        errors: dict[str, str] = {}
        if self.status == ContractStatus.SIGNED and self.signed_on is None:
            errors["signed_on"] = gettext("Enter the date the contract was signed.")
        if self.status == ContractStatus.TERMINATED and self.terminated_on is None:
            errors["terminated_on"] = gettext("Enter the date the contract was terminated.")
        if (
            self.signed_on is not None
            and self.terminated_on is not None
            and self.terminated_on < self.signed_on
        ):
            errors["terminated_on"] = gettext(
                "The termination date cannot be before the signing date."
            )
        if errors:
            raise ValidationError(errors)
