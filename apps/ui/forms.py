from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from django import forms
from django.db.models import Model, QuerySet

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
