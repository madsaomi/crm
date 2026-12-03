"""What ``components/comments.html`` renders for one record and one user."""

from __future__ import annotations

from dataclasses import dataclass

from django.db.models import Model
from django.urls import reverse
from django.utils.functional import SimpleLazyObject

from apps.ui.routing import screen_url_name

from .forms import CommentForm
from .models import Comment, comments_for
from .policy import can_archive_comment

ADD = "add"
ARCHIVE = "archive"


def comment_url_name(url_prefix: str, action: str) -> str:
    """``comment_url_name("students:student", ADD)`` → ``students:student_comment_add``."""
    return screen_url_name(url_prefix, f"comment_{action}")


@dataclass(frozen=True)
class FeedItem:
    comment: Comment
    archive_url: str | None  # set only when the user may archive it


@dataclass(frozen=True)
class CommentFeed:
    items: list[FeedItem]
    form: CommentForm
    add_url: str | None  # set only when the user may comment


def build_feed(
    target: Model, user, *, url_prefix: str, can_comment: bool, form: CommentForm | None = None
) -> CommentFeed:
    """The feed of ``target``; URL names come from the host's ``url_prefix``.

    Hosts call this through ``CommentFeedMixin.build_comment_feed``, which
    decides ``can_comment`` in one place.
    """

    def items():
        return [
            FeedItem(
                comment=comment,
                archive_url=(
                    reverse(comment_url_name(url_prefix, ARCHIVE), args=[target.pk, comment.pk])
                    if can_comment and can_archive_comment(user, comment)
                    else None
                ),
            )
            for comment in comments_for(target)
        ]

    add_url = reverse(comment_url_name(url_prefix, ADD), args=[target.pk]) if can_comment else None
    return CommentFeed(items=SimpleLazyObject(items), form=form or CommentForm(), add_url=add_url)
