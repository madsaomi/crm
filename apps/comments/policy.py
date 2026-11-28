"""Who may do what with an existing comment."""

from __future__ import annotations

from apps.accounts.roles import is_admin

from .models import Comment


def can_archive_comment(user, comment: Comment) -> bool:
    """Only the author or an administrator may archive a comment."""
    return user.is_authenticated and (comment.author_id == user.pk or is_admin(user))
