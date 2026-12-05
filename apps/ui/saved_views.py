from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.http import Http404, HttpResponseBadRequest, HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext as _

from apps.accounts.roles import is_admin

from .models import SavedView


class SavedViewForm(forms.Form):
    name = forms.CharField(max_length=SavedView._meta.get_field("name").max_length)
    shared = forms.BooleanField(required=False)


def saved_view_context(request, list_key, list_url, query, *, query_for=None):
    """The saved-view chips of one list.

    ``query_for(view)`` is the query a view applies for this reader; a section
    narrows it when the stored filters hold something the reader may not see
    (a phone search for a teacher), so the chip's link never carries it.
    """
    admin = is_admin(request.user)
    query_for = query_for or (lambda view: view.query)
    views = SavedView.objects.filter(list_key=list_key).filter(
        Q(owner=request.user) | Q(shared=True)
    )
    return {
        "action_url": _list_url(list_url, query),
        "can_share": admin,
        "name_max_length": SavedViewForm.base_fields["name"].max_length,
        "items": [
            {
                "id": view.pk,
                "name": view.name,
                "url": _list_url(list_url, query_for(view)),
                "active": query_for(view) == query,
                "shared": view.shared,
                "can_delete": admin if view.shared else view.owner_id == request.user.pk,
            }
            for view in views
        ],
    }


def change_saved_view(request, list_key, list_url, query):
    admin = is_admin(request.user)
    action = request.POST.get("saved_view_action")
    if action == "save":
        form = SavedViewForm(request.POST)
        if not form.is_valid():
            return HttpResponseBadRequest()
        if form.cleaned_data["shared"] and not admin:
            raise PermissionDenied
        _view, created = SavedView.objects.get_or_create(
            owner=request.user,
            list_key=list_key,
            name=form.cleaned_data["name"],
            defaults={"query": query, "shared": form.cleaned_data["shared"]},
        )
        if created:
            messages.success(request, _("View saved."))
        else:
            messages.error(request, _("You already have a view with this name."))
    elif action == "delete":
        try:
            pk = forms.IntegerField(min_value=1, max_value=2**63 - 1).clean(
                request.POST.get("saved_view_id")
            )
        except ValidationError as exc:
            raise Http404 from exc
        allowed = Q(owner=request.user, shared=False)
        if admin:
            allowed |= Q(shared=True)
        view = get_object_or_404(SavedView.objects.filter(allowed), list_key=list_key, pk=pk)
        view.archive(by=request.user)
        messages.success(request, _("View removed."))
    else:
        return HttpResponseBadRequest()
    return HttpResponseRedirect(_list_url(list_url, query))


def _list_url(list_url, query):
    return f"{list_url}?{query}" if query else list_url
