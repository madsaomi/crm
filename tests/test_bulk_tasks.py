"""Mass task creation via the original lists and the short-form modal."""

import pytest
from django.contrib.messages import get_messages
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.attendance.models import AttendanceStatus
from apps.billing.models import Charge
from apps.students.models import Student
from apps.tasks.models import Task
from apps.waitlist.models import Application, ApplicationStatus
from tests import test_catchups as tc

pytestmark = pytest.mark.django_db
world = tc.world

MODAL = {"HTTP_X_CRM_MODAL": "1", "HTTP_HX_REQUEST": "true"}


def bulk_url(source, *ids, back=""):
    return reverse(
        "tasks:bulk_create",
        args=[source],
        query={"ids": ",".join(map(str, ids)), "next": back},
    )


def task_fields(assignee, title="Follow up"):
    return {
        "title": title,
        "assignee": assignee.pk,
        "due_date": timezone.localdate().isoformat(),
        "due_time": "14:15",
        "description": "Please call.",
    }


def application(world, student, **fields):
    return Application(
        student=student, direction=world["group"].direction, level=world["group"].level, **fields
    )


def test_student_list_keeps_excel_and_adds_a_modal_action(client, world):
    client.force_login(world["admin"])
    page = client.get(reverse("students:student_list"))
    assert page.status_code == 200
    actions = {action.url: action.modal for action in page.context["bulk_actions"]}
    assert actions == {
        reverse("students:student_export"): False,
        reverse("tasks:bulk_create", args=["students"]): True,
    }


def test_creates_and_audits_each_student_task_once(client, world):
    manager = world["manager"]
    assignee = world["supporter"]
    client.force_login(manager)
    client.cookies["django_language"] = "en"
    ids = {world["student"].pk, world["behind"].pk}
    back = reverse("students:student_list", query={"sort": "last_name"})
    url = bulk_url("students", *ids, 999_999, back=back)

    page = client.get(url)
    assert page.status_code == 200
    assert b"<html" in page.content
    assert page.context["form"].initial["assignee"] == manager.pk
    assert {record.pk for record in page.context["records"]} == ids

    response = client.post(url, task_fields(assignee))
    assert response.status_code == 302
    assert response["Location"] == back
    assert "Tasks created: 2" in [str(message) for message in get_messages(response.wsgi_request)]
    assert set(Task.objects.values_list("student_id", flat=True)) == ids
    assert Task.objects.filter(created_by=manager, assignee=assignee, application=None).count() == 2
    assert Task.history.filter(history_user=manager, history_type="+").count() == 2

    assert client.post(url, task_fields(assignee)).status_code == 302
    assert Task.objects.count() == 2


def test_modal_uses_application_list_filters_on_post(client, world):
    manager = world["manager"]
    client.force_login(manager)
    client.cookies["django_language"] = "en"
    visible = application(world, world["student"])
    visible.save()
    declined = application(
        world,
        world["behind"],
        status=ApplicationStatus.DECLINED,
        status_reason="No longer interested",
    )
    declined.save()
    back = reverse("waitlist:application_list", query={"status": ApplicationStatus.NEW})
    url = bulk_url("applications", visible.pk, declined.pk, back=back)

    page = client.get(url, **MODAL)
    assert page.status_code == 200
    assert b"<html" not in page.content
    assert b'hx-target="#modal-body"' in page.content
    assert b"<details>" in page.content
    assert page.context["page_title"] == "Task for 1 application"
    assert str(page.context["form"].initial["title"]) == "Call back"

    response = client.post(url, task_fields(manager), **MODAL)
    assert response.status_code == 200
    assert response["HX-Redirect"] == back
    task = Task.objects.get()
    assert task.application == visible
    assert task.student_id is None


def test_debtors_include_only_students_who_owe(client, world):
    manager = world["manager"]
    client.force_login(manager)
    client.cookies["django_language"] = "en"
    Charge.objects.create(
        enrollment=world["enrollment"],
        billing_month=tc.MONTH,
        base_price=690_000,
        lessons=12,
        calculated_amount=690_000,
        amount=690_000,
    )
    url = bulk_url("debtors", world["student"].pk, world["behind"].pk)
    form = client.get(url).context["form"]
    assert str(form.initial["title"]) == "Remind about payment"
    assert client.post(url, task_fields(manager)).status_code == 302
    assert Task.objects.get().student == world["student"]


def test_queue_reuses_the_visible_absences_and_creates_a_task_per_row(client, world):
    manager = world["manager"]
    lessons = tc.open_september(world)
    marks = [
        tc.attendance_services.set_attendance(
            lesson, world["enrollment"], status=status, by=manager
        )
        for lesson, status in zip(
            lessons[:3],
            [AttendanceStatus.ABSENT, AttendanceStatus.EXCUSED, AttendanceStatus.PRESENT],
            strict=True,
        )
    ]
    client.force_login(manager)
    back = reverse("catchups:queue", query={"group": world["group"].pk})
    url = bulk_url("absences", *(mark.pk for mark in marks), back=back)
    assert reverse("tasks:bulk_create", args=["absences"]).encode() in client.get(back).content
    for _ in range(2):
        assert client.post(url, task_fields(manager))["Location"] == back
        assert Task.objects.filter(student=world["student"]).count() == 2


def test_teacher_can_create_for_only_their_students_and_only_for_self(client, world):
    teacher = world["teacher"]
    client.force_login(teacher)
    own, other = world["student"], world["behind"]
    url = bulk_url("students", own.pk, other.pk)
    page = client.get(url)
    assert page.context["records"] == [own]
    assert list(page.context["form"].fields["assignee"].queryset) == [teacher]
    assert client.get(bulk_url("students", other.pk)).status_code == 400
    modal_error = client.get(bulk_url("students", other.pk), **MODAL)
    assert modal_error.status_code == 200
    assert b'role="alert"' in modal_error.content
    assert b"<form" not in modal_error.content

    response = client.post(url, task_fields(world["manager"]))
    assert "assignee" in response.context["form"].errors
    assert not Task.objects.exists()
    assert client.post(url, task_fields(teacher)).status_code == 302
    assert Task.objects.get(assignee=teacher).student == own


@pytest.mark.parametrize("source", ["debtors", "applications", "absences"])
def test_teacher_is_forbidden_where_the_source_list_is_forbidden(client, world, source):
    client.force_login(world["teacher"])
    url = bulk_url(source, 1)
    assert client.get(url).status_code == 403
    assert client.post(url, task_fields(world["teacher"])).status_code == 403


@pytest.mark.parametrize("ids", ["", "1,x", "1,０", "0", "9223372036854775808"])
def test_invalid_selections_are_bad_requests(client, world, ids):
    client.force_login(world["manager"])
    response = client.get(bulk_url("students", ids))
    assert response.status_code == 400
    assert response["HX-Reswap"] == "none"


def test_selection_limit_applies_before_deduplication(client, world):
    manager = world["manager"]
    client.force_login(manager)
    pk = world["student"].pk
    assert client.get(bulk_url("students", *([pk] * 200))).status_code == 200
    assert client.post(bulk_url("students", *([pk] * 201)), task_fields(manager)).status_code == 400
    assert not Task.objects.exists()


def test_next_is_restricted_to_the_source_list(client, world):
    manager = world["manager"]
    client.force_login(manager)
    url = bulk_url("students", world["student"].pk, back="https://other.example/students/?q=no")
    response = client.post(url, task_fields(manager))
    assert response["Location"] == reverse("students:student_list")


def test_fifty_rows_do_not_add_per_record_queries(client, world):
    manager = world["manager"]
    client.force_login(manager)
    students = Student.objects.bulk_create(
        [Student(first_name="Student", last_name=str(index)) for index in range(51)]
    )
    applications = Application.objects.bulk_create(
        [application(world, student) for student in students]
    )
    small_url = bulk_url("applications", applications[0].pk)
    large_url = bulk_url("applications", *(record.pk for record in applications[1:]))

    with CaptureQueriesContext(connection) as small_get:
        assert client.get(small_url, **MODAL).status_code == 200
    with CaptureQueriesContext(connection) as large_get:
        assert len(client.get(large_url, **MODAL).context["records"]) == 50
    assert len(large_get) == len(small_get)

    fields = task_fields(manager)
    with CaptureQueriesContext(connection) as small_post:
        assert client.post(small_url, fields)["Location"] == reverse("waitlist:application_list")
    with CaptureQueriesContext(connection) as large_post:
        assert client.post(large_url, fields)["Location"] == reverse("waitlist:application_list")
    assert Task.objects.count() == 51
    assert len(large_post) <= len(small_post) + 2  # Backend-dependent bulk insert batch sizes.
