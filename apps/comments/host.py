"""``CommentFeedMixin``: puts a comment feed on a record card.

The card view is the single source of comment access for its records: the
card renders the feed with it, and the endpoints mounted by
``apps.comments.urls.comment_urls(route, host_view=TheCardView)`` ask the
same view who may comment and how to re-render the feed.
"""

from __future__ import annotations

from typing import Any

from django.db.models import Model

from apps.accounts.roles import Role, can_act_as

from .feed import CommentFeed, build_feed
from .forms import CommentForm
from .models import comments_for


class CommentFeedMixin:
    """Put before ``ArchivableDetailView`` on a record card.

    * ``comment_roles`` may comment (default: the section's ``write_roles``);
      authors archive their own comments, administrators any.
    * The context gets ``comment_feed`` for ``components/comments.html``.
    * The card's history includes the comments (archived ones too).
    """

    comment_roles: tuple[Role, ...] | None = None

    # Provided by the section class / ArchivableDetailView this is combined with.
    model: type[Model]
    url_prefix: str
    write_roles: tuple[Role, ...]

    @classmethod
    def get_comment_roles(cls) -> tuple[Role, ...]:
        return cls.comment_roles if cls.comment_roles is not None else cls.write_roles

    @classmethod
    def can_comment(cls, user, target: Model) -> bool:
        """May ``user`` comment on ``target``? (``target`` leaves room for per-record rules.)"""
        return can_act_as(user, *cls.get_comment_roles())

    @classmethod
    def build_comment_feed(
        cls, target: Model, user, *, form: CommentForm | None = None
    ) -> CommentFeed:
        return build_feed(
            target,
            user,
            url_prefix=cls.url_prefix,
            can_comment=cls.can_comment(user, target),
            form=form,
        )

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["comment_feed"] = self.build_comment_feed(self.object, self.request.user)
        return context

    def get_history_records(self) -> list[Model]:
        return [
            *super().get_history_records(),
            *comments_for(self.object, include_archived=True),
        ]
