"""System checks guarding the conventions of ``apps.core.models``."""

from __future__ import annotations

from django.apps import apps
from django.core import checks
from django.db import models

from .models import ArchivableModel

ARCHIVE_BASE_MANAGER = "all_objects"


def base_manager_errors(model: type[models.Model]) -> list[checks.CheckMessage]:
    """``core.E001`` if an archivable model's base manager is not ``all_objects``.

    Django inherits ``base_manager_name`` from the abstract parent, so this only
    fires when a subclass overrides it; archived rows would then vanish from
    related lookups (``enrollment.student`` raising DoesNotExist).
    """
    if model._meta.abstract or not issubclass(model, ArchivableModel):
        return []
    if model._meta.base_manager.name == ARCHIVE_BASE_MANAGER:
        return []
    return [
        checks.Error(
            f"{model._meta.label} must use '{ARCHIVE_BASE_MANAGER}' as its base manager.",
            hint="Do not override base_manager_name; inherit Meta from AuditedModel.Meta.",
            obj=model,
            id="core.E001",
        )
    ]


@checks.register(checks.Tags.models)
def check_archivable_models(app_configs=None, **kwargs) -> list[checks.CheckMessage]:
    configs = app_configs or apps.get_app_configs()
    return [
        error for config in configs for m in config.get_models() for error in base_manager_errors(m)
    ]
