"""Attendance and lesson routes, under the ``attendance`` namespace."""

from django.urls import path

from . import views

app_name = "attendance"

urlpatterns = [
    path(
        "groups/<int:pk>/attendance/",
        views.GroupAttendanceView.as_view(),
        name="group_attendance",
    ),
    path(
        "groups/<int:pk>/attendance/open-month/",
        views.OpenMonthView.as_view(),
        name="group_attendance_open_month",
    ),
    path(
        "groups/<int:pk>/attendance/mark/",
        views.MarkAttendanceView.as_view(),
        name="group_attendance_mark",
    ),
    path("lessons/<int:pk>/cancel/", views.CancelLessonView.as_view(), name="lesson_cancel"),
    path(
        "lessons/<int:pk>/reschedule/",
        views.RescheduleLessonView.as_view(),
        name="lesson_reschedule",
    ),
    path("lessons/<int:pk>/replan/", views.ReplanLessonView.as_view(), name="lesson_replan"),
]
