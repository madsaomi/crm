"""Reference data screens.

Mounted at ``/references/`` (``config/urls.py``) under the ``catalog`` URL
namespace: the URL speaks the user's language ("references"), the namespace
matches the app. Each list view's ``url_prefix`` must start with ``catalog:``.
"""

from apps.ui.urls import archivable_urls

from . import forms, views

app_name = "catalog"

urlpatterns = [
    *archivable_urls("branches", list_view=views.BranchListView, form_class=forms.BranchForm),
    *archivable_urls("rooms", list_view=views.RoomListView, form_class=forms.RoomForm),
    *archivable_urls(
        "directions", list_view=views.DirectionListView, form_class=forms.DirectionForm
    ),
    *archivable_urls("levels", list_view=views.LevelListView, form_class=forms.LevelForm),
    *archivable_urls("textbooks", list_view=views.TextbookListView, form_class=forms.TextbookForm),
]
