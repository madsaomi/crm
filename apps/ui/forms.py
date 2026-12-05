from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from django import forms
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.db.models import Model, QuerySet
from django.utils.translation import gettext_lazy as _

from apps.core.money import parse_sum
from apps.core.months import validate_supported
from apps.core.versions import EditVersion, add_version_field

_CHECKABLE = (forms.CheckboxInput, forms.CheckboxSelectMultiple, forms.RadioSelect)


def selectable(queryset: QuerySet, current: Iterable[int | None]) -> QuerySet:
    """Choices for a form field: rows that are not archived, plus the current values.

    ``queryset`` is normally ``Model.objects.all()`` (archived rows hidden);
    ``current`` holds the primary keys the edited object already points at, so
    editing a room whose branch was archived keeps (and re-validates) that
    branch instead of failing or silently dropping it.
    """
    pks = [pk for pk in current if pk is not None]
    if not pks:
        return queryset
    return (queryset | queryset.model._base_manager.filter(pk__in=pks)).distinct()


def add_validation_error(form: forms.BaseForm, error: ValidationError) -> None:
    """Show ``error`` on ``form``: each message next to the field it names when
    the form has that field, else above the form."""
    if not hasattr(error, "error_dict"):
        if getattr(error, "code", None) == "stale_record":
            form.reload_required = True
        form.add_error(None, error)
        return
    for name, messages in error.error_dict.items():
        target = name if name in form.fields else None
        if name == NON_FIELD_ERRORS:
            target = None
        form.add_error(target, messages)


class StyledFormMixin:
    """Applies the shared ``.input`` style to text-like widgets.

    Checkboxes and radio lists keep the browser look; the ``form_field``
    component lays them out.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if not isinstance(field.widget, _CHECKABLE):
                css = field.widget.attrs.get("class", "")
                field.widget.attrs["class"] = f"{css} input".strip()

    @property
    def layout_sections(self):
        """Resolve opt-in fieldsets to visible bound fields after form setup."""
        fieldsets = getattr(self, "fieldsets", ())
        if not fieldsets:
            return ()
        remaining = {field.name: field for field in self.visible_fields()}
        wide_fields = getattr(self, "wide_fields", ())
        wide_widgets = (forms.Textarea, *_CHECKABLE)

        def layout(names):
            fields = []
            for name in names:
                field = remaining.pop(name, None)
                if field is not None:
                    wide = name in wide_fields or isinstance(field.field.widget, wide_widgets)
                    fields.append((field, wide))
            return fields

        sections = [(title, layout(names)) for title, names in fieldsets]
        if remaining:
            sections.append(("", layout(list(remaining))))
        return [(title, fields) for title, fields in sections if fields]


class ArchivingInlineFormSet(forms.BaseInlineFormSet):
    """Inline formset over archivable child rows (``AuditedModel``).

    A row the user removes is archived on behalf of ``actor`` instead of being
    deleted (``AuditedModel.delete()`` refuses), so it stays in the history
    and can be restored. Archived rows are not shown: the formset reads the
    default manager, which hides them.
    """

    def __init__(self, *args: Any, actor, **kwargs: Any) -> None:
        self.actor = actor
        super().__init__(*args, **kwargs)

    def delete_existing(self, obj: Model, commit: bool = True) -> None:
        if commit:
            obj.archive(by=self.actor)

    def add_fields(self, form, index):
        super().add_fields(form, index)
        if form.instance.pk is not None:
            add_version_field(form, form.instance)

    def check_versions(self):
        for form in sorted(self.initial_forms, key=lambda form: form.instance.pk or 0):
            version = EditVersion.from_form(form)
            if version is not None:
                version.lock_and_check(form.instance)


class ArchiveForm(StyledFormMixin, forms.Form):
    """Cancelling a row made by mistake (a charge, a payment, a contract):
    the reason is required and kept on the row."""

    archive_reason = forms.CharField(label=_("Reason"), max_length=200)


class SumField(forms.IntegerField):
    """A whole amount in sums, typed the way people write it: ``690 000``."""

    widget = forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "off", "data-sum": ""})

    def __init__(self, *args, **kwargs) -> None:
        kwargs.setdefault("min_value", 0)
        super().__init__(*args, **kwargs)

    def to_python(self, value):
        if isinstance(value, str):
            value = parse_sum(value)
        return super().to_python(value)

    def prepare_value(self, value):
        if isinstance(value, int):
            return f"{value:,}".replace(",", " ")
        return value


MONTH_FORMAT = "%Y-%m"


class MonthField(forms.DateField):
    """A month as ``YYYY-MM``; cleans to the first day of that month, within
    the CRM's years (``apps.core.months``)."""

    default_validators = [validate_supported]

    def __init__(self, **kwargs) -> None:
        kwargs.setdefault("input_formats", [MONTH_FORMAT])
        super().__init__(**kwargs)
