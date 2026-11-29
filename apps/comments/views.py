"""POST endpoints of a record's comment feed: add and archive.

Not mounted on their own: ``apps.comments.urls.comment_urls`` mounts them
under a host card view (a ``CommentFeedMixin``), which decides who may
comment and renders the feed, so a comment can only be posted on record
types that opted in. HTMX requests get the re-rendered feed back; plain
POSTs are redirected to the record's page.
"""

from __future__ import annotations

from functools import cached_property
from typing import Any

from django.contrib import messages
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.db.models import Model
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.utils.translation import gettext as _
from django.views import View

from apps.accounts.access import RoleRequiredMixin
from apps.accounts.roles import Role

from .forms import CommentForm
from .host import CommentFeedMixin
from .models import Comment, comments_for
from .policy import can_archive_comment

FEED_TEMPLATE = "components/comments.html"


class CommentFeedView(RoleRequiredMixin, View):
    """Shared by the feed endpoints; ``host_view`` is set by ``comment_urls``."""

    http_method_names = ["post"]
    host_view: type[CommentFeedMixin] | None = None

    def get_host_view(self) -> type[CommentFeedMixin]:
        if self.host_view is None:
            raise ImproperlyConfigured(f"{type(self).__name__} must set host_view.")
        return self.host_view

    @property
    def allowed_roles(self) -> tuple[Role, ...]:  # type: ignore[override]
        return self.get_host_view().get_comment_roles()

    @cached_property
    def target(self) -> Model:
        # The base manager reaches archived records: their feed stays usable.
        # A record outside the host section's scope is a 404, as on its card.
        host = self.get_host_view()
        records = host.scope_queryset(host.model._base_manager.all(), self.request.user)
        return get_object_or_404(records, pk=self.kwargs["pk"])

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        # ``self.target`` is resolved first, so an out-of-scope record is a 404.
        if not self.get_host_view().can_comment(request.user, self.target):
            raise PermissionDenied
        return self.handle(request)

    def handle(self, request: HttpRequest) -> HttpResponse:
        raise NotImplementedError

    def respond(self, *, done: str = "", form: CommentForm | None = None) -> HttpResponse:
        """The re-rendered feed for HTMX (errors inline), else a redirect with a message."""
        if self.request.headers.get("HX-Request") == "true":
            feed = self.get_host_view().build_comment_feed(
                self.target, self.request.user, form=form
            )
            return TemplateResponse(self.request, FEED_TEMPLATE, {"feed": feed})
        if form is not None and form.errors:
            messages.error(self.request, " ".join(form.errors.get("text", [])))
        elif done:
            messages.success(self.request, done)
        return redirect(self.target.get_absolute_url())


class CommentCreateView(CommentFeedView):
    def handle(self, request: HttpRequest) -> HttpResponse:
        form = CommentForm(request.POST)
        if not form.is_valid():
            return self.respond(form=form)
        comment = form.save(commit=False)
        comment.target = self.target
        comment.author = request.user
        comment.save()
        return self.respond(done=_("Comment added."))


class CommentArchiveView(CommentFeedView):
    def handle(self, request: HttpRequest) -> HttpResponse:
        comment: Comment = get_object_or_404(
            comments_for(self.target), pk=self.kwargs["comment_pk"]
        )
        if not can_archive_comment(request.user, comment):
            raise PermissionDenied
        comment.archive(by=request.user)
        return self.respond(done=_("Comment moved to the archive."))
