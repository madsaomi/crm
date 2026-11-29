from __future__ import annotations

from django.core.exceptions import ImproperlyConfigured
from django.urls import URLPattern, path

from apps.ui.routing import split_url_prefix

from .feed import ADD, ARCHIVE, comment_url_name
from .host import CommentFeedMixin
from .views import CommentArchiveView, CommentCreateView


def comment_urls(route: str, *, host_view: type[CommentFeedMixin]) -> list[URLPattern]:
    """Mount the comment feed of the records a card view shows.

    ``host_view`` is the record card (a ``CommentFeedMixin``); its model,
    ``url_prefix`` and comment roles configure the endpoints. For the student
    card (``url_prefix = "students:student"``) and ``route = "students"``::

        urlpatterns += comment_urls("students", host_view=StudentDetailView)

    yields ``students:student_comment_add`` at ``students/<pk>/comments/add/``
    and ``students:student_comment_archive`` at
    ``students/<pk>/comments/<comment_pk>/archive/``.
    """
    if not (isinstance(host_view, type) and issubclass(host_view, CommentFeedMixin)):
        raise ImproperlyConfigured(
            f"comment_urls(host_view=...) must be a CommentFeedMixin view, got {host_view!r}."
        )
    model = getattr(host_view, "model", None)
    if model is None or not callable(getattr(model, "get_absolute_url", None)):
        raise ImproperlyConfigured(
            f"{host_view.__name__}.model must be set and define get_absolute_url()."
        )
    split_url_prefix(host_view.url_prefix, owner=f"{host_view.__name__}.url_prefix")
    comment_roles = host_view.get_comment_roles()
    if not comment_roles:
        raise ImproperlyConfigured(f"{host_view.__name__} lets no role comment.")
    unreadable = set(comment_roles) - set(host_view.read_roles)
    if unreadable:
        raise ImproperlyConfigured(
            f"{host_view.__name__}: comment_roles {sorted(unreadable)} cannot read the "
            f"records (not in read_roles)."
        )
    return [
        path(
            f"{route}/<int:pk>/comments/add/",
            CommentCreateView.as_view(host_view=host_view),
            name=_local_name(host_view.url_prefix, ADD),
        ),
        path(
            f"{route}/<int:pk>/comments/<int:comment_pk>/archive/",
            CommentArchiveView.as_view(host_view=host_view),
            name=_local_name(host_view.url_prefix, ARCHIVE),
        ),
    ]


def _local_name(url_prefix: str, action: str) -> str:
    """The URL name inside the including urls module (without the namespace)."""
    return comment_url_name(url_prefix, action).partition(":")[2]
