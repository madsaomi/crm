from __future__ import annotations

from django.core.exceptions import ImproperlyConfigured
from django.forms import ModelForm
from django.urls import URLPattern, path
from django.views import View

from apps.core.models import ArchivableModel

from .routing import split_url_prefix
from .views import (
    ArchivableDetailView,
    ArchivableListView,
    ArchiveView,
    RestoreView,
    WriteCreateView,
    WriteUpdateView,
)

# What a section view must agree on with its list view.
_SECTION_ATTRIBUTES = ("model", "url_prefix", "read_roles", "write_roles")


def archivable_urls(
    route: str,
    *,
    list_view: type[ArchivableListView],
    form_class: type[ModelForm],
    create_view: type[WriteCreateView] | None = None,
    update_view: type[WriteUpdateView] | None = None,
    archive_view: type[ArchiveView] | None = None,
    restore_view: type[RestoreView] | None = None,
    detail_view: type[ArchivableDetailView] | None = None,
) -> list[URLPattern]:
    """The URLs of an archivable section: list, create, update, archive, restore
    and, with ``detail_view``, the record card.

    ``list_view`` describes the section: model, ``url_prefix =
    "namespace:name"``, header section, sidebar, ``read_roles`` and
    ``write_roles``. With ``url_prefix = "catalog:branch"`` and ``route =
    "branches"`` this yields ``catalog:branch_list`` at ``branches/``,
    ``catalog:branch_create`` at ``branches/add/``, ``..._update`` at
    ``branches/<pk>/edit/``, ``..._archive`` / ``..._restore`` and, with a
    card, ``..._detail`` at ``branches/<pk>/``; the including urls module must
    declare ``app_name = "catalog"``.

    Screens not passed use the generic views, configured from ``list_view``.
    A section with its own behaviour passes a subclass of the generic view
    (``create_view=``, ``update_view=``, ``archive_view=``, ``restore_view=``,
    ``detail_view=``) that inherits the section class, so it declares the same
    model, ``url_prefix`` and roles itself. Only ``form_class`` is handed to
    the form views; nothing else is set on a passed view, and a mismatch with
    ``list_view`` is an error rather than a silent override.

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
    _, name = split_url_prefix(prefix, owner=f"{list_view.__name__}.url_prefix")
    section = {
        "model": model,
        "url_prefix": prefix,
        "section_key": list_view.section_key,
        "nav_template": list_view.nav_template,
        "nav_key": list_view.nav_key,
        "read_roles": list_view.read_roles,
        "write_roles": list_view.write_roles,
    }

    def screen(role: str, passed: type[View] | None, default: type[View], **extra) -> View:
        """The view function for one screen: the passed view as it is, or the generic one."""
        if passed is None:
            return default.as_view(**section, **extra)
        _check_section_view(role, passed, default, list_view)
        return passed.as_view(**extra)

    patterns = [
        path(f"{route}/", list_view.as_view(), name=f"{name}_list"),
        path(
            f"{route}/add/",
            screen("create", create_view, WriteCreateView, form_class=form_class),
            name=f"{name}_create",
        ),
        path(
            f"{route}/<int:pk>/edit/",
            screen("update", update_view, WriteUpdateView, form_class=form_class),
            name=f"{name}_update",
        ),
        path(
            f"{route}/<int:pk>/archive/",
            screen("archive", archive_view, ArchiveView),
            name=f"{name}_archive",
        ),
        path(
            f"{route}/<int:pk>/restore/",
            screen("restore", restore_view, RestoreView),
            name=f"{name}_restore",
        ),
    ]
    if detail_view is not None:
        patterns.append(
            path(
                f"{route}/<int:pk>/",
                screen("detail", detail_view, ArchivableDetailView),
                name=f"{name}_detail",
            )
        )
    return patterns


def _check_section_view(
    role: str, view: type[View], default: type[View], list_view: type[ArchivableListView]
) -> None:
    if not (isinstance(view, type) and issubclass(view, default)):
        raise ImproperlyConfigured(
            f"archivable_urls({role}_view=...) must be a subclass of {default.__name__}, "
            f"got {view!r}."
        )
    for attribute in _SECTION_ATTRIBUTES:
        if getattr(view, attribute) != getattr(list_view, attribute):
            raise ImproperlyConfigured(
                f"archivable_urls({role}_view={view.__name__}): {attribute} is "
                f"{getattr(view, attribute)!r}, but {list_view.__name__} has "
                f"{getattr(list_view, attribute)!r}. Inherit the section class in both."
            )
