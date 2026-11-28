"""Comment feeds attached to any record (student, group, application; SPEC §6.2)."""

from __future__ import annotations

from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.utils.text import Truncator
from django.utils.translation import gettext_lazy as _

from apps.core.models import AuditedModel


class AuthorChangeError(ValueError):
    """Raised when code tries to re-attribute an existing comment."""


class Comment(AuditedModel):
    """One comment in a record's feed.

    The author is set when the comment is created and never changes. Comments
    are archived, not deleted; only the author or an administrator may do it
    (``apps.comments.policy``). Hosts read their feed with ``comments_for``;
    there is deliberately no ``GenericRelation`` on the host, which would
    cascade-delete comments.
    """

    content_type = models.ForeignKey(
        ContentType, on_delete=models.PROTECT, editable=False, related_name="+"
    )
    object_id = models.PositiveBigIntegerField(editable=False)
    target = GenericForeignKey("content_type", "object_id")
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("author"),
        on_delete=models.PROTECT,
        editable=False,
        related_name="comments",
    )
    text = models.TextField(_("comment"), max_length=2000)

    class Meta(AuditedModel.Meta):
        verbose_name = _("comment")
        verbose_name_plural = _("comments")
        ordering = ["-created_at", "-pk"]
        indexes = [models.Index(fields=["content_type", "object_id"], name="comment_target_idx")]

    def __str__(self) -> str:
        return Truncator(self.text).chars(60)

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        instance._stored_author_id = instance.__dict__.get("author_id")
        return instance

    def save(self, *args, **kwargs) -> None:
        stored = getattr(self, "_stored_author_id", None)
        if stored is not None and self.author_id != stored:
            raise AuthorChangeError("A comment's author cannot be changed.")
        super().save(*args, **kwargs)
        self._stored_author_id = self.author_id


def comments_for(target: models.Model, *, include_archived: bool = False) -> models.QuerySet:
    """The feed of ``target``, newest first, with authors loaded."""
    manager = Comment.all_objects if include_archived else Comment.objects
    return manager.filter(
        content_type=ContentType.objects.get_for_model(target), object_id=target.pk
    ).select_related("author")
