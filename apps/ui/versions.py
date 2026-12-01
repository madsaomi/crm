from django.http import Http404

from apps.core.models import AuditedModel
from apps.core.versions import VERSION_FIELD, EditVersion, add_version_field
from apps.realtime.topics import topic_for


class VersionedFormMixin:
    """Attach the snapshot to the form and keep it on validation errors."""

    version_missing_record = False
    show_record_presence = False

    def get_edit_record(self, form):
        return None

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        record = self.get_edit_record(form)
        if record is not None or self.version_missing_record:
            add_version_field(form, record)
        return form

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if self.show_record_presence:
            context["realtime_topic"] = topic_for(self.get_edit_record(context["form"]))
        return context


class VersionedModelUpdateMixin(VersionedFormMixin):
    def get_object(self, queryset=None):
        try:
            return super().get_object(queryset)
        except Http404:
            if (
                self.request.method != "POST"
                or not self.request.POST.get(VERSION_FIELD)
                or not issubclass(self.model, AuditedModel)
            ):
                raise
            archived = self.scope_queryset(self.model.all_objects.archived(), self.request.user)
            return super().get_object(archived)

    def get_edit_record(self, form):
        return form.instance if isinstance(form.instance, AuditedModel) else None

    def check_version(self, form):
        version = EditVersion.from_form(form)
        if version is not None and version.lock_and_check(form.instance).is_archived:
            raise Http404
