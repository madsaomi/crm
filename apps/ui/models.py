from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.models import AuditedModel, unique_among_not_archived


class SavedView(AuditedModel):
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name=_("owner"), on_delete=models.PROTECT
    )
    list_key = models.CharField(_("list"), max_length=150)
    name = models.CharField(_("name"), max_length=100)
    query = models.TextField(_("filters"), blank=True)
    shared = models.BooleanField(_("shared"), default=False)

    class Meta(AuditedModel.Meta):
        verbose_name = _("saved view")
        verbose_name_plural = _("saved views")
        ordering = ("name", "pk")
        constraints = [
            unique_among_not_archived(
                "owner",
                "list_key",
                "name",
                name="ui_saved_view_name_uniq",
                message=_("You already have a view with this name."),
            ),
        ]
        indexes = [models.Index(fields=("list_key", "shared"), name="ui_saved_view_list_idx")]

    def __str__(self) -> str:
        return self.name
