"""Abstract building blocks shared by every domain model.

Vocabulary: rows are **archived**, never deleted. "Active" is reserved for
domain statuses (an active enrollment, an active group) and is not used here.

Domain models (students, groups, payments, ...) inherit from ``AuditedModel``
and get, without extra code:

* creation / modification timestamps,
* archiving instead of deletion, recording who archived a row,
* a full change history recording who changed what, when and why.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from simple_history.models import HistoricalRecords

if TYPE_CHECKING:
    from django.contrib.auth.base_user import AbstractBaseUser


class ArchiveInsteadOfDeleteError(Exception):
    """Raised when code tries to delete an archivable row."""

    def __init__(self, model: type[models.Model]) -> None:
        super().__init__(
            f"{model.__name__} rows are archived, not deleted: call "
            f"archive(by=user). Use hard_delete() only for deliberate maintenance."
        )


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(_("created at"), auto_now_add=True)
    updated_at = models.DateTimeField(_("updated at"), auto_now=True)

    class Meta:
        abstract = True


class DeleteGuardedQuerySet(models.QuerySet):
    """Bulk ``delete()`` is refused; ``hard_delete()`` is the explicit escape hatch."""

    def delete(self) -> tuple[int, dict[str, int]]:
        raise ArchiveInsteadOfDeleteError(self.model)

    def hard_delete(self) -> tuple[int, dict[str, int]]:
        return super().delete()


class ArchivableQuerySet(DeleteGuardedQuerySet):
    """Queryset over all rows; available only through ``Model.all_objects``."""

    def archived(self) -> ArchivableQuerySet:
        return self.filter(archived_at__isnull=False)

    def not_archived(self) -> ArchivableQuerySet:
        return self.filter(archived_at__isnull=True)


class NotArchivedManager(models.Manager.from_queryset(DeleteGuardedQuerySet)):
    """Default manager: archived rows are invisible."""

    def get_queryset(self) -> DeleteGuardedQuerySet:
        return super().get_queryset().filter(archived_at__isnull=True)


ArchivableManager = models.Manager.from_queryset(ArchivableQuerySet)


class ArchivableModel(models.Model):
    """Rows are archived rather than deleted, so mistakes can be undone.

    * ``objects`` sees only rows that are not archived;
      ``all_objects`` sees everything and offers ``archived()`` / ``not_archived()``.
    * ``archive(by=user)`` / ``restore(by=user)`` return ``True`` if they changed
      anything.
    * ``delete()`` raises ``ArchiveInsteadOfDeleteError``; ``hard_delete()``
      removes the row physically and is for deliberate maintenance only.
    """

    archived_at = models.DateTimeField(_("archived at"), null=True, blank=True, editable=False)
    archived_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("archived by"),
        null=True,
        blank=True,
        editable=False,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    objects = NotArchivedManager()
    all_objects = ArchivableManager()

    class Meta:
        abstract = True
        # Related-object access must still reach archived rows.
        base_manager_name = "all_objects"

    @property
    def is_archived(self) -> bool:
        return self.archived_at is not None

    def archive(self, *, by: AbstractBaseUser) -> bool:
        if self.is_archived:
            return False
        self.archived_at = timezone.now()
        self.archived_by = by
        self._persist_archive_state(by)
        return True

    def restore(self, *, by: AbstractBaseUser) -> bool:
        if not self.is_archived:
            return False
        self.archived_at = None
        self.archived_by = None
        self._persist_archive_state(by)
        return True

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        raise ArchiveInsteadOfDeleteError(type(self))

    def hard_delete(self, using: str | None = None, keep_parents: bool = False):
        return super().delete(using=using, keep_parents=keep_parents)

    # --- extension hooks -------------------------------------------------

    def _archive_update_fields(self) -> list[str]:
        return ["archived_at", "archived_by"]

    def _persist_archive_state(self, by: AbstractBaseUser) -> None:
        self.save(update_fields=self._archive_update_fields())


class AuditedModel(TimeStampedModel, ArchivableModel):
    """Base class for every business entity in the CRM.

    Rules for subclasses:

    * Prefer ``class Meta(AuditedModel.Meta):`` when declaring ``Meta``. The base
      manager must stay ``all_objects`` so related lookups still reach
      archived rows; Django inherits it from this class even for a plain
      ``class Meta``, and the ``core.E001`` system check fails if a subclass
      overrides it.
    * Uniqueness must ignore archived rows, otherwise an archived record blocks
      re-creating it::

          constraints = [
              models.UniqueConstraint(
                  fields=["contract_number"],
                  condition=models.Q(archived_at__isnull=True),
                  name="uniq_contract_number_not_archived",
              ),
          ]

    * Save on behalf of a user with ``save_as(user, reason=...)`` when the
      change does not happen inside a web request.
    """

    history = HistoricalRecords(inherit=True)

    class Meta(TimeStampedModel.Meta, ArchivableModel.Meta):
        abstract = True

    def save_as(
        self, user: AbstractBaseUser | None, *, reason: str | None = None, **save_kwargs: Any
    ) -> None:
        """Save and attribute the history row to ``user`` (with optional ``reason``).

        The attribution is cleared afterwards so it cannot leak into a later,
        unrelated ``save()`` of the same instance.
        """
        self._history_user = user
        if reason is not None:
            self._change_reason = reason
        try:
            self.save(**save_kwargs)
        finally:
            self.__dict__.pop("_history_user", None)
            self.__dict__.pop("_change_reason", None)

    def _archive_update_fields(self) -> list[str]:
        return [*super()._archive_update_fields(), "updated_at"]

    def _persist_archive_state(self, by: AbstractBaseUser) -> None:
        self.save_as(by, update_fields=self._archive_update_fields())
