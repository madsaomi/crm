"""Compare a submitted edit with the current version of a locked record."""

from dataclasses import dataclass

from django import forms
from django.core.exceptions import ValidationError
from django.utils import formats, timezone
from django.utils.translation import gettext as _

VERSION_FIELD = "record_version"


def record_version(record) -> str:
    return f"{record.pk}:{record.updated_at.isoformat()}" if record is not None else "new"


def version_field():
    return forms.CharField(widget=forms.HiddenInput, required=False)


def add_version_field(form, record) -> None:
    form.fields[VERSION_FIELD] = version_field()
    form.initial[VERSION_FIELD] = record_version(record)


@dataclass(frozen=True)
class EditVersion:
    value: str

    @classmethod
    def from_form(cls, form):
        return (
            cls(form.cleaned_data.get(VERSION_FIELD, "")) if VERSION_FIELD in form.fields else None
        )

    def lock_and_check(self, record, *, allow_missing=False):
        locked = type(record).all_objects.select_for_update().filter(pk=record.pk).first()
        if locked is None and not allow_missing:
            raise ValidationError(_("This record no longer exists."), code="stale_record")
        self.check(locked)
        return locked

    def check(self, locked, *, previous=None) -> None:
        """Call within the transaction that locked the row (or its owning row)."""
        if self.value and self.value == record_version(locked):
            return
        # ASSUMPTION(Q-23): keep the submitted values and explain the conflict.
        changed = locked if locked is not None else previous
        if not self.value or changed is None:
            raise ValidationError(
                _("Reload the page to see the latest version before saving."), code="stale_record"
            )
        history = changed.history.select_related("history_user").first()
        user = history.history_user if history else None
        when = timezone.localtime(history.history_date if history else changed.updated_at)
        raise ValidationError(
            _("This record was changed by %(who)s at %(when)s. Reload the page to see changes."),
            params={
                "who": str(user) if user else _("Unknown user"),
                "when": formats.date_format(when, "DATETIME_FORMAT"),
            },
            code="stale_record",
        )
