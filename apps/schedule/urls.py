"""Schedule screens, mounted at ``/schedule/`` under the ``schedule`` namespace:
the grid at ``schedule/`` and bookings at ``schedule/bookings/...``."""

from django.urls import path

from apps.ui.urls import archivable_urls

from . import views
from .forms import RoomBookingForm

app_name = "schedule"

urlpatterns = [
    path("", views.ScheduleGridView.as_view(), name="grid"),
    *archivable_urls(
        "bookings",
        list_view=views.BookingListView,
        section=views.BookingSection,
        form_class=RoomBookingForm,
        create_view=views.BookingCreateView,
        update_view=views.BookingUpdateView,
        detail_view=views.BookingDetailView,
        archive_view=views.BookingArchiveView,
        restore_view=views.BookingRestoreView,
    ),
]
