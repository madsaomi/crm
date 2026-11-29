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
    ScreenMixin,
    SectionAccessMixin,
    WriteCreateView,
    WriteUpdateView,
)

# What a section view must agree on with its list view.
_SECTION_ATTRIBUTES = ("model", "url_prefix", "read_roles", "write_roles", "restore_roles")
# Copied from the list view when a section class is synthesised (no ``section=``).
_SCREEN_ATTRIBUTES = ("section_key", "nav_template", "nav_key", "list_url_name")
# Behaviour a list view may only change through an explicit section class.
_ACCESS_METHODS = ("scope_queryset", "can_read", "can_write", "can_restore")


def archivable_urls(
    route: str,
    *,
    list_view: type[ArchivableListView],
    form_class: type[ModelForm],
    section: type[SectionAccessMixin] | None = None,
    create_view: type[WriteCreateView] | None = None,
    update_view: type[WriteUpdateView] | None = None,
    archive_view: type[ArchiveView] | None = None,
    restore_view: type[RestoreView] | None = None,
    detail_view: type[ArchivableDetailView] | None = None,
) -> list[URLPattern]:
    """The URLs of an archivable section: list, create, update, archive, restore
    and, with ``detail_view``, the record card.

    ``section`` is the section class (a ``SectionAccessMixin`` + ``ScreenMixin``
    subclass: model, ``url_prefix = "namespace:name"``, header section,
    sidebar, roles and ``scope_queryset``) that ``list_view`` and every passed
    view inherit. With ``url_prefix = "catalog:branch"`` and ``route =
    "branches"`` this yields ``catalog:branch_list`` at ``branches/``,
    ``catalog:branch_create`` at ``branches/add/``, ``..._update`` at
    ``branches/<pk>/edit/``, ``..._archive`` / ``..._restore`` and, with a
    card, ``..._detail`` at ``branches/<pk>/``; the including urls module must
    declare ``app_name = "catalog"``.

    Screens not passed use the generic views *built on the section class*
    (``class _(section, WriteUpdateView)``), so the section's methods —
    ``scope_queryset`` above all — apply to them as they do to its own
    views. A section with its own behaviour passes a subclass of the generic
    view (``create_view=``, ``update_view=``, ``archive_view=``,
    ``restore_view=``, ``detail_view=``) that inherits the section class. Only
    ``form_class`` is handed to the form views; nothing else is set on a
    passed view, and a mismatch with ``list_view`` is an error rather than a
    silent override.

    Without ``section`` the section is taken from ``list_view``'s attributes
    (reference data); that is refused when ``list_view`` changes access
    behaviour (``scope_queryset``, ``can_*``), which only a section class can
    carry to the other screens — failing closed instead of leaving them
    unscoped.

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
    section_class = _resolve_section(list_view, section)

    def screen(role: str, passed: type[View] | None, default: type[View], **extra) -> View:
        """The view function for one screen: the passed view as it is, or the generic one."""
        if passed is None:
            return section_view(section_class, default).as_view(**extra)
        _check_section_view(role, passed, default, list_view, section)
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


def section_view(section: type, default: type[View]) -> type[View]:
    """The generic ``default`` screen combined with ``section`` (methods included)."""
    return type(
        f"{section.__name__}{default.__name__}",
        (section, default),
        {"__module__": section.__module__, "__doc__": default.__doc__},
    )


def _function(attribute):
    """The plain function behind a method or classmethod looked up on a class."""
    return getattr(attribute, "__func__", attribute)


def _overrides(cls: type, method: str) -> bool:
    return _function(getattr(cls, method)) is not _function(getattr(SectionAccessMixin, method))


def _resolve_section(
    list_view: type[ArchivableListView], section: type[SectionAccessMixin] | None
) -> type:
    if section is not None:
        if not (
            isinstance(section, type)
            and issubclass(section, SectionAccessMixin)
            and issubclass(section, ScreenMixin)
        ):
            raise ImproperlyConfigured(
                f"archivable_urls(section=...) must be a SectionAccessMixin + ScreenMixin "
                f"class, got {section!r}."
            )
        if not issubclass(list_view, section):
            raise ImproperlyConfigured(
                f"{list_view.__name__} must inherit the section class {section.__name__}."
            )
        return section
    changed = [method for method in _ACCESS_METHODS if _overrides(list_view, method)]
    if changed:
        raise ImproperlyConfigured(
            f"{list_view.__name__} overrides {', '.join(changed)}; pass its section class "
            f"as archivable_urls(section=...) so every screen of the section applies it."
        )
    attributes = {attr: getattr(list_view, attr) for attr in _SECTION_ATTRIBUTES}
    attributes.update({attr: getattr(list_view, attr) for attr in _SCREEN_ATTRIBUTES})
    attributes["__module__"] = list_view.__module__
    return type(f"{list_view.__name__}Section", (SectionAccessMixin, ScreenMixin), attributes)


def _check_section_view(
    role: str,
    view: type[View],
    default: type[View],
    list_view: type[ArchivableListView],
    section: type | None,
) -> None:
    if not (isinstance(view, type) and issubclass(view, default)):
        raise ImproperlyConfigured(
            f"archivable_urls({role}_view=...) must be a subclass of {default.__name__}, "
            f"got {view!r}."
        )
    if section is not None and not issubclass(view, section):
        raise ImproperlyConfigured(
            f"archivable_urls({role}_view={view.__name__}) must inherit the section class "
            f"{section.__name__}."
        )
    for attribute in _SECTION_ATTRIBUTES:
        if getattr(view, attribute) != getattr(list_view, attribute):
            raise ImproperlyConfigured(
                f"archivable_urls({role}_view={view.__name__}): {attribute} is "
                f"{getattr(view, attribute)!r}, but {list_view.__name__} has "
                f"{getattr(list_view, attribute)!r}. Inherit the section class in both."
            )
    if _function(view.scope_queryset) is not _function(list_view.scope_queryset):
        raise ImproperlyConfigured(
            f"archivable_urls({role}_view={view.__name__}) scopes rows differently from "
            f"{list_view.__name__}. Inherit the section class in both."
        )
