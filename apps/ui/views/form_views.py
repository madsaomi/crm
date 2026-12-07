"""Write forms: create / edit, optionally with an inline formset."""

from __future__ import annotations

from functools import cached_property
from typing import Any

from django.contrib import messages
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import transaction
from django.db.models import Model
from django.forms import BaseModelForm
from django.http import HttpResponse, HttpResponseRedirect
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.generic import CreateView, UpdateView

from ..forms import ArchivingInlineFormSet, add_validation_error
from ..versions import VersionedModelUpdateMixin
from .access import ScopedObjectMixin, WriteRequiredMixin
from .screen import ScreenMixin


class WriteFormView(WriteRequiredMixin, ScreenMixin):
    template_name = "ui/form.html"
    success_message: str = gettext_lazy("Saved.")

    def get_success_url(self) -> str:
        return self.get_list_url()

    def get_cancel_url(self) -> str:
        return self.get_list_url()

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["cancel_url"] = self.get_cancel_url()
        return context

    def form_valid(self, form: BaseModelForm) -> HttpResponse:
        try:
            with transaction.atomic():
                self.check_version(form)
                saved = self.save_forms(form)
        except ValidationError as error:
            add_validation_error(form, error)
            return self.form_invalid(form)
        self.object = saved
        messages.success(self.request, self.success_message)
        return HttpResponseRedirect(self.get_success_url())

    def check_version(self, form: BaseModelForm) -> None:
        """Generic edits lock here. Domain services check under their own locks."""

    def save_forms(self, form: BaseModelForm) -> Model:
        """Persist a valid submission (runs in one transaction); returns the saved object.

        A ``ValidationError`` raised here (a rule re-checked under a lock, a
        refusal of a service) rolls the transaction back and is shown on the
        form, next to the fields it names.
        """
        return form.save()


class InlineFormsetMixin:
    """Put before ``WriteCreateView`` / ``WriteUpdateView``: the form is saved
    together with an inline formset of child rows (a student's contacts).

    ``formset_class`` is built with ``inlineformset_factory(...,
    formset=ArchivingInlineFormSet)``; rows removed in the form are archived on
    behalf of the signed-in user. The page re-renders with both sets of errors
    unless both are valid; then parent and children are saved atomically.
    The template renders ``formset`` (``components/formset.html``).
    """

    formset_class: type[ArchivingInlineFormSet] | None = None

    def get_formset_class(self) -> type[ArchivingInlineFormSet]:
        if self.formset_class is None:
            raise ImproperlyConfigured(f"{type(self).__name__} must set formset_class.")
        return self.formset_class

    def get_formset_kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "instance": self.object if self.object is not None else self.model(),
            "actor": self.request.user,
        }
        if self.request.method == "POST":
            kwargs.update(data=self.request.POST, files=self.request.FILES)
        return kwargs

    @cached_property
    def formset(self) -> ArchivingInlineFormSet:
        return self.get_formset_class()(**self.get_formset_kwargs())

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["formset"] = self.formset
        return context

    def form_valid(self, form: BaseModelForm) -> HttpResponse:
        if not self.formset.is_valid():
            return self.form_invalid(form)
        return super().form_valid(form)

    def check_version(self, form: BaseModelForm) -> None:
        super().check_version(form)
        self.formset.check_versions()

    def save_forms(self, form: BaseModelForm) -> Model:
        obj = super().save_forms(form)
        self.formset.instance = obj
        self.formset.save()
        return obj


class WriteCreateView(WriteFormView, CreateView):
    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["page_title"] = getattr(self.model, "create_title", None) or (
            _("New %(name)s") % {"name": self.model._meta.verbose_name}
        )
        context["breadcrumbs"] = [self.list_crumb()]
        return context


class WriteUpdateView(ScopedObjectMixin, VersionedModelUpdateMixin, WriteFormView, UpdateView):
    """Edits rows visible through the default manager and the section's scope;
    for archivable models that excludes archived rows (404), so they must be
    restored first."""

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["page_title"] = _("Edit: %(what)s") % {"what": self.object}
        crumbs = [self.list_crumb()]
        if hasattr(self.object, "get_absolute_url"):
            crumbs.append({"label": str(self.object), "url": self.object.get_absolute_url()})
        context["breadcrumbs"] = crumbs
        return context
