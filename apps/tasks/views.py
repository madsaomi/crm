from dataclasses import replace
from functools import cached_property

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db.models import Count, Q
from django.http import Http404
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from apps.accounts.access import role_required
from apps.core.versions import VERSION_FIELD, EditVersion
from apps.ui.home import ShownStat
from apps.ui.listing import Column, RowAction
from apps.ui.views import (
    ANY_STAFF_ROLE,
    ArchivableDetailView,
    ArchivableListView,
    ArchiveView,
    RestoreView,
    RowActionView,
    ScreenMixin,
    SectionAccessMixin,
    WriteCreateView,
    WriteUpdateView,
    safe_next_url,
)

from . import policy, realtime, services
from .forms import ResultForm, TaskForm
from .models import Task, TaskStatus
from .presentation import history_withheld, linked_record, with_related_records
from .registration import home_tasks, overdue_stat

TABS = (
    ("overdue", _("Overdue")),
    ("today", _("Today")),
    ("soon", _("Upcoming")),
    ("done", _("Completed")),
)


@role_required(*ANY_STAFF_ROLE)
@require_GET
@never_cache
def home_fragment(request, fragment):
    today = timezone.localdate()
    if fragment == "my-tasks":
        return render(request, "tasks/home_panel.html", {"panel": home_tasks(request.user, today)})
    if fragment == "overdue-tasks":
        stat = ShownStat(_("Overdue tasks"), overdue_stat(request.user, today))
        return render(request, "dashboard/stat.html", {"stat": stat})
    raise Http404


class TaskSection(SectionAccessMixin, ScreenMixin):
    model = Task
    section_key = "tasks"
    url_prefix = "tasks:task"
    write_roles = ANY_STAFF_ROLE

    @classmethod
    def scope_queryset(cls, queryset, user):
        return policy.visible_tasks(queryset, user)


class TaskListView(TaskSection, ArchivableListView):
    template_name = "tasks/list.html"
    live_fragments = {"live-list": "ui/list_rows.html"}
    create_label = _("New task")
    empty_text = _("No tasks for this period.")

    @cached_property
    def tab(self):
        requested = self.request.GET.get("tab")
        return requested if requested in dict(TABS) else "today"

    @cached_property
    def assignee_options(self):
        user = self.request.user
        staff = get_user_model().objects.order_by("last_name", "first_name", "username")
        if not policy.can_assign_others(user):
            visible = policy.visible_tasks(Task.all_objects.all(), user)
            staff = staff.filter(pk__in=visible.values("assignee_id"))
        return [
            ("mine", _("Mine")),
            ("all", _("All")),
            *((str(person.pk), str(person)) for person in staff.exclude(pk=user.pk)),
        ]

    @cached_property
    def assignee(self):
        value = self.request.GET.get("assignee")
        return value if value in dict(self.assignee_options) else "mine"

    def get_saved_view_extra_params(self):
        return {**super().get_saved_view_extra_params(), "tab": self.tab, "assignee": self.assignee}

    @cached_property
    def today(self):
        # One date for the rows and the tab counts, so they never disagree at midnight.
        return timezone.localdate()

    def assigned_tasks(self):
        """The chosen assignee's tasks (archive toggle included), any period, not yet scoped."""
        tasks = super().get_base_queryset()
        if self.assignee != "all":
            tasks = tasks.filter(
                assignee_id=(self.request.user.pk if self.assignee == "mine" else self.assignee)
            )
        return tasks

    @cached_property
    def tab_counts(self):
        # "Completed" gets no count: it only ever grows and says nothing about the day.
        # The rows are scoped later, in get_queryset(); the counts must be scoped too,
        # or "All" would count tasks a teacher may not see.
        open_tasks = Q(status=TaskStatus.OPEN)
        tasks = self.scope_queryset(self.assigned_tasks(), self.request.user)
        return tasks.aggregate(
            overdue=Count("pk", filter=open_tasks & Q(due_date__lt=self.today)),
            today=Count("pk", filter=open_tasks & Q(due_date=self.today)),
            soon=Count("pk", filter=open_tasks & Q(due_date__gt=self.today)),
        )

    def get_base_queryset(self):
        tasks = with_related_records(self.assigned_tasks(), self.request.user)
        if self.tab == "done":
            return tasks.filter(status=TaskStatus.DONE).order_by("-done_at", "-pk")
        lookup = {"overdue": "due_date__lt", "today": "due_date", "soon": "due_date__gt"}[self.tab]
        return tasks.filter(status=TaskStatus.OPEN, **{lookup: self.today}).order_by(
            "due_date", "due_time", "pk"
        )

    def get_columns(self):
        def related(task):
            return linked_record(task, self.request.user)

        return (
            Column(label=_("Task"), value="title", link=Task.get_absolute_url),
            Column(
                label=_("Due"),
                value=lambda task: task,
                template_name="tasks/due.html",
                sort="due_date",
            ),
            Column(label=_("Assignee"), value="assignee", sort="assignee__last_name"),
            Column(
                label=_("Related record"),
                value=lambda task: related(task) or "—",
                link=lambda task: record.get_absolute_url() if (record := related(task)) else None,
            ),
        )

    def get_row_actions(self):
        # Close in the modal and come back to this tab, assignee and sort. The page
        # is dropped: closing the last task on the last page would leave it empty (404).
        query = self.request.GET.copy()
        query.pop("page", None)
        back = f"{self.request.path}?{query.urlencode()}" if query else self.request.path
        return (
            RowAction(
                label=_("Mark done"),
                url_for=lambda task: reverse(
                    self.url_name("close"), args=[task.pk], query={"next": back}
                ),
                modal=True,
                visible=lambda task, user: not task.is_archived and task.status == TaskStatus.OPEN,
            ),
            RowAction(
                label=_("Reopen"),
                url_name=self.url_name("reopen"),
                method="post",
                versioned=True,
                visible=lambda task, user: not task.is_archived and task.status == TaskStatus.DONE,
            ),
            *(
                replace(action, versioned=action.method == "post")
                for action in super().get_row_actions()
            ),
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        return {
            **context,
            "realtime_list_topic": realtime.list_topic(self.request.user),
            "tabs": [(key, label, self.tab_counts.get(key)) for key, label in TABS],
            "tab": self.tab,
            "assignee": self.assignee,
            "assignee_options": self.assignee_options,
            "is_filtered": self.assignee != "mine" or self.show_archived(),
        }


class TaskDetailView(TaskSection, ArchivableDetailView):
    template_name = "tasks/detail.html"
    show_record_presence = True
    live_fragments = {"task-details": "tasks/details_fragment.html"}

    def get_queryset(self):
        return with_related_records(super().get_queryset(), self.request.user).select_related(
            "created_by", "done_by"
        )

    def get_history_withheld_fields(self):
        return history_withheld(self.request.user)

    def get_context_data(self, **kwargs):
        return {
            **super().get_context_data(**kwargs),
            "version_actions": True,
            "linked": linked_record(self.object, self.request.user),
        }


class TaskFormMixin:
    form_class = TaskForm

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "user": self.request.user}

    def get_cancel_url(self):
        return safe_next_url(self.request, self.request.GET.get("next")) or (
            self.object.get_absolute_url() if self.object else self.get_list_url()
        )

    def get_success_url(self):
        return self.get_cancel_url()

    def save_forms(self, form):
        return services.save_task(
            form.save(commit=False), by=self.request.user, version=EditVersion.from_form(form)
        )


class TaskCreateView(TaskSection, TaskFormMixin, WriteCreateView):
    def get_initial(self):
        initial = {"assignee": self.request.user.pk, "due_date": timezone.localdate()}
        for field, choices in (
            ("student", policy.linkable_students),
            ("group", policy.linkable_groups),
            ("application", policy.linkable_applications),
        ):
            value = self.request.GET.get(field, "")
            if value.isascii() and value.isdigit() and len(value) <= 18:
                if choices(self.request.user).filter(pk=value).exists():
                    initial[field] = value
                    break
        return initial


class TaskUpdateView(TaskSection, TaskFormMixin, WriteUpdateView):
    show_record_presence = True

    def check_version(self, form):
        # The service compares the snapshot after locking the task.
        pass


class TaskCloseView(TaskSection, WriteUpdateView):
    form_class = ResultForm
    show_record_presence = True
    success_message = _("Task completed.")

    def get_queryset(self):
        return Task.objects.filter(status=TaskStatus.OPEN)

    def check_version(self, form):
        pass  # close_task checks under its lock

    def save_forms(self, form):
        return services.close_task(
            self.object,
            by=self.request.user,
            result=form.cleaned_data["result"],
            version=EditVersion.from_form(form),
        )

    def get_cancel_url(self):
        return (
            safe_next_url(self.request, self.request.GET.get("next"))
            or self.object.get_absolute_url()
        )

    def get_success_url(self):
        return self.get_cancel_url()

    def get_context_data(self, **kwargs):
        return {
            **super().get_context_data(**kwargs),
            "page_title": _("Complete task “%(task)s”") % {"task": self.object},
            "submit_label": _("Mark done"),
        }


class TaskReopenView(TaskSection, RowActionView):
    def perform(self, obj):
        try:
            services.reopen_task(
                obj,
                by=self.request.user,
                version=EditVersion(self.request.POST.get(VERSION_FIELD, "")),
            )
        except ValidationError as error:
            messages.error(self.request, " ".join(error.messages))
        else:
            messages.success(self.request, _("Task reopened."))


class TaskArchiveView(TaskSection, ArchiveView):
    def archive_record(self, obj):
        return services.archive_task(
            obj, by=self.request.user, version=EditVersion(self.request.POST.get(VERSION_FIELD, ""))
        )


class TaskRestoreView(TaskSection, RestoreView):
    def restore_record(self, obj):
        return services.restore_task(
            obj, by=self.request.user, version=EditVersion(self.request.POST.get(VERSION_FIELD, ""))
        )
