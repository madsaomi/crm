from __future__ import annotations

from django.core.exceptions import ImproperlyConfigured
from django.forms import ModelForm
from django.urls import URLPattern, path

from apps.core.models import ArchivableModel

from .views import ArchivableListView, ArchiveView, RestoreView, WriteCreateView, WriteUpdateView


def archivable_urls(
    route: str, *, list_view: type[ArchivableListView], form_class: type[ModelForm]
) -> list[URLPattern]:
    """The five URLs of an archivable list: list, create, update, archive, restore.

    Everything else comes from ``list_view``: the model, the URL names (from
    ``url_prefix = "namespace:name"``), the sidebar and ``write_roles``. With
    ``url_prefix = "catalog:branch"`` and ``route = "branches"`` this yields
    ``catalog:branch_list`` at ``branches/``, ``catalog:branch_create`` at
    ``branches/add/`` and so on; the including urls module must declare
    ``app_name = "catalog"``.

    Raises ``ImproperlyConfigured`` at import time if the pieces disagree.
    """
    model = list_view.model
    if model is None or not issubclass(model, ArchivableModel):
        raise ImproperlyConfigured(f"{list_view.__name__}.model must be an ArchivableModel.")
    if form_class._meta.model is not model:
        raise ImproperlyConfigured(
            f"{form_class.__name__} edits {form_class._meta.model}, "
            f"but {list_view.__name__} lists {model}."
        )
    prefix = list_view.url_prefix
    if prefix.count(":") != 1:
        raise ImproperlyConfigured(
            f"{list_view.__name__}.url_prefix must look like 'namespace:name'."
        )
    name = prefix.split(":")[1]
    shared = {
        "model": model,
        "list_url_name": f"{prefix}_list",
        "nav_template": list_view.nav_template,
        "nav_key": list_view.nav_key,
        "write_roles": list_view.write_roles,
    }
    return [
        path(f"{route}/", list_view.as_view(), name=f"{name}_list"),
        path(
            f"{route}/add/",
            WriteCreateView.as_view(form_class=form_class, **shared),
            name=f"{name}_create",
        ),
        path(
            f"{route}/<int:pk>/edit/",
            WriteUpdateView.as_view(form_class=form_class, **shared),
            name=f"{name}_update",
        ),
        path(f"{route}/<int:pk>/archive/", ArchiveView.as_view(**shared), name=f"{name}_archive"),
        path(f"{route}/<int:pk>/restore/", RestoreView.as_view(**shared), name=f"{name}_restore"),
    ]
