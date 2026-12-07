"""Generic CRM screens: filtered lists, record cards, forms and POST row actions.

Access: ``read_roles`` (every staff role by default) may open lists and cards;
``write_roles`` (administrators by default) may add, edit and archive;
``restore_roles`` (administrators by default, SPEC §6.1) may restore. Which
*rows* a user reaches is decided by ``scope_queryset`` (all rows by default; a
teacher sees only their own groups). A section declares all of this once on
its section class (a ``SectionAccessMixin`` + ``ScreenMixin`` subclass with
``url_prefix``) and every list, card, form and action view of the section
inherits it, so screens never show buttons the target views would refuse and
no screen reaches a row outside the user's scope.
``apps.ui.urls.archivable_urls(section=...)`` builds the generic views on the
section class; a section with its own create / update / archive / restore /
card behaviour passes subclasses that inherit the same section class.

The code lives beside this file: ``access`` (roles and scope), ``screen``
(menu position, URL names, live fragments, redirects), ``list_views``,
``detail_views``, ``form_views`` and ``action_views``. This module keeps every
name importable as ``apps.ui.views``.
"""

from .access import (
    ANY_STAFF_ROLE,
    ReadRequiredMixin,
    RestoreRequiredMixin,
    ScopedObjectMixin,
    SectionAccessMixin,
    WriteRequiredMixin,
)
from .action_views import ArchiveView, RestoreView, RowActionView
from .detail_views import ArchivableDetailView, _merge_withheld
from .form_views import InlineFormsetMixin, WriteCreateView, WriteFormView, WriteUpdateView
from .list_views import ArchivableListView, FilteredListView
from .screen import ScreenMixin, list_total, redirect_back, safe_next_url

__all__ = [
    "ANY_STAFF_ROLE",
    "ArchivableDetailView",
    "ArchivableListView",
    "ArchiveView",
    "FilteredListView",
    "InlineFormsetMixin",
    "ReadRequiredMixin",
    "RestoreRequiredMixin",
    "RestoreView",
    "RowActionView",
    "ScreenMixin",
    "ScopedObjectMixin",
    "SectionAccessMixin",
    "WriteCreateView",
    "WriteFormView",
    "WriteRequiredMixin",
    "WriteUpdateView",
    "_merge_withheld",
    "list_total",
    "redirect_back",
    "safe_next_url",
]
