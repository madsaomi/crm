"""``CommentFeedMixin``: puts a comment feed on a record card.

The card view is the single source of comment access for its records: the
card renders the feed with it, and the endpoints mounted by
``apps.comments.urls.comment_urls(route, host_view=TheCardView)`` ask the
same view who may comment and how to re-render the feed.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from django.db.models import Model, QuerySet
from django.template.response import TemplateResponse

from apps.accounts.roles import Role, can_act_as

from .feed import CommentFeed, build_feed
from .forms import CommentForm, focused_comment_form
from .models import comments_for


class CommentFeedMixin:
    """Put before ``ArchivableDetailView`` on a record card.

    * ``comment_roles`` may comment (default: the section's ``write_roles``)
      on records inside the section's ``scope_queryset``; they must be among
      the ``read_roles`` (``comment_urls`` checks). Authors archive their own
      comments, administrators any.
    * The context gets ``comment_feed`` for ``components/comments.html``.
    * The card's history includes the comments (archived ones too).
    """

    comment_roles: tuple[Role, ...] | None = None

    # Provided by the section class / ArchivableDetailView this is combined with.
    model: type[Model]
    url_prefix: str
    read_roles: tuple[Role, ...]
    write_roles: tuple[Role, ...]
    scope_queryset: Callable[[QuerySet, Any], QuerySet]
    is_scoped: Callable[[], bool]

    @classmethod
    def get_comment_roles(cls) -> tuple[Role, ...]:
        return cls.comment_roles if cls.comment_roles is not None else cls.write_roles

    @classmethod
    def can_comment(cls, user, target: Model) -> bool:
        """May ``user`` comment on ``target``: a comment role, and ``target`` in scope."""
        if not can_act_as(user, *cls.get_comment_roles()):
            return False
        if not cls.is_scoped():
            return True
        in_scope = cls.scope_queryset(cls.model._base_manager.filter(pk=target.pk), user)
        return in_scope.exists()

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

    @classmethod
    def render_comment_response(cls, request, target, *, form=None, focus_text=False):
        """The re-rendered feed; ``focus_text`` (a comment was just added) puts
        the cursor back in the empty text box. Hosts that override this keep
        the same signature."""
        if form is None and focus_text:
            form = focused_comment_form()
        feed = cls.build_comment_feed(target, request.user, form=form)
        return TemplateResponse(request, "components/comments.html", {"feed": feed})

    def get_history_records(self) -> list[Model]:
        return [
            *super().get_history_records(),
            *comments_for(self.object, include_archived=True),
        ]
