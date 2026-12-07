"""The groups themselves: the list, the card, add / edit, archive and restore."""

from __future__ import annotations

from typing import Any

from django.db.models import Model, Q, QuerySet
from django.urls import reverse
from django.utils.text import capfirst
from django.utils.translation import gettext_lazy as _

from apps.accounts.roles import Role
from apps.catalog.choices import branch_choices, direction_choices
from apps.comments.host import CommentFeedMixin
from apps.comments.models import Comment
from apps.ui.activity import Note, build_activity
from apps.ui.exports import ExcelExportMixin
from apps.ui.listing import Column, ListFilter
from apps.ui.views import (
    ArchivableDetailView,
    ArchivableListView,
    ArchiveView,
    RestoreView,
    WriteCreateView,
    WriteUpdateView,
)

from .. import services
from ..enrollment_table import group_enrollments_table
from ..models import Enrollment, Group, GroupStatus, _short_name
from ..policy import can_see_price, history_withheld_fields
from ..seats import is_full, seats_label, with_enrolled_count
from ..weekdays import DaysPattern, pattern_condition
from .base import (
    GROUP_RELATIONS,
    GroupSection,
    _my_groups_choices,
    _parse_time,
    _slot,
    _teacher_choices,
)


class GroupListView(ExcelExportMixin, GroupSection, ArchivableListView):
    export_url_name = "groups:group_export"
    select_related = GROUP_RELATIONS
    filters = (
        ListFilter(
            param="branch", label=_("Branch"), lookup="room__branch", choices=branch_choices
        ),
        ListFilter(
            param="direction", label=_("Direction"), lookup="direction", choices=direction_choices
        ),
        ListFilter(param="teacher", label=_("Teacher"), lookup="teacher", choices=_teacher_choices),
        ListFilter(
            param="status",
            label=_("Status"),
            lookup="status",
            choices=lambda user: GroupStatus.choices,
        ),
        ListFilter(
            param="days",
            label=_("Days"),
            lookup=pattern_condition,
            choices=lambda user: DaysPattern.choices,
        ),
        ListFilter(
            param="mine",
            label=_("My groups"),
            lookup="responsible_manager",
            choices=_my_groups_choices,
        ),
    )
    columns = (
        Column(
            label=_("Group"),
            value="name",
            link=Group.get_absolute_url,
            sort="direction__name",
            nowrap=True,
        ),
        Column(
            label=_("Room"),
            value=lambda group: group.room.name,
            sort="room__name",
            nowrap=True,
        ),
        Column(label=_("Days and time"), value=_slot, sort="start_time", nowrap=True),
        Column(
            label=_("Teacher"),
            value=lambda group: _short_name(group.teacher),
            sort="teacher__last_name",
            nowrap=True,
        ),
        Column(
            label=_("Students / seats"),
            value=seats_label,
            template_name="groups/_seats_cell.html",
            sort="enrolled_count",
        ),
        Column(
            label=_("Status"),
            value=lambda group: group.get_status_display(),
            template_name="groups/_status_cell.html",
            sort="status",
        ),
    )
    empty_text = _("No groups yet.")

    def get_base_queryset(self) -> QuerySet:
        return with_enrolled_count(super().get_base_queryset())

    def get_search_condition(self, term: str) -> Q:
        """Every word must match a part of the shown name (teacher, level, days
        as MWF / TTS, start time as 9:00) or the direction or room."""
        condition = Q()
        for word in term.split():
            matches = (
                Q(teacher__first_name__icontains=word)
                | Q(teacher__last_name__icontains=word)
                | Q(teacher__username__icontains=word)
                | Q(level__name__icontains=word)
                | Q(direction__name__icontains=word)
                | Q(room__name__icontains=word)
            )
            if word.lower() in (DaysPattern.MWF, DaysPattern.TTS):
                matches |= Q(weekdays=DaysPattern(word.lower()).mask)
            start = _parse_time(word)
            if start is not None:
                matches |= Q(start_time=start)
            condition &= matches
        return condition


class GroupDetailView(GroupSection, CommentFeedMixin, ArchivableDetailView):
    """The group card: details, the group's students, comments, history.

    Teachers comment on their own groups (the section's scope); who may
    change groups also enrolls, transfers and marks students as left here.
    """

    show_record_presence = True
    live_fragments = {
        "group-details": "groups/group_details_fragment.html",
        "group-students": "groups/group_students_fragment.html",
    }

    template_name = "groups/group_detail.html"
    comment_roles = (Role.ADMIN, Role.MANAGER, Role.SUPPORTER, Role.TEACHER)

    def get_queryset(self) -> QuerySet:
        return with_enrolled_count(super().get_queryset().select_related(*GROUP_RELATIONS))

    def get_history_withheld_fields(self) -> dict[type[Model], frozenset[str]]:
        return history_withheld_fields(self.request.user)

    def get_history_records(self) -> list[Model]:
        return [*super().get_history_records(), *Enrollment.all_objects.filter(group=self.object)]

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        group = self.object
        user = self.request.user
        can_change = self.can_write(user)
        can_enroll = can_change and group.enrollment_refusal(enrolled=group.enrolled_count) is None
        context.update(
            show_price=can_see_price(user),
            seats=seats_label(group),
            is_full=is_full(group),
            enrollments=group_enrollments_table(group, user, can_change=can_change),
            enroll_url=reverse(self.url_name("enroll"), args=[group.pk]) if can_enroll else None,
        )
        # One feed: the comments (shown as written) and the card's history.
        feed = context["comment_feed"]
        context["activity"] = build_activity(
            [
                Note(at=item.comment.created_at, author=item.comment.author, payload=item)
                for item in feed.items
            ],
            context["history"],
            hidden_kinds=[capfirst(Comment._meta.verbose_name)],
        )
        return context


class GroupFormMixin:
    template_name = "groups/group_form.html"

    def get_success_url(self) -> str:
        return self.object.get_absolute_url()

    def save_forms(self, form) -> Group:
        # The form checked the schedule already; ``save_group`` checks it again
        # with the room and teacher locked, so a concurrent save cannot slip in.
        return services.save_group(form.save(commit=False), by=self.request.user)


class GroupArchiveView(GroupSection, ArchiveView):
    """A group with students is not archived: they must be transferred or leave first."""

    def archive_record(self, obj: Group) -> bool:
        return services.archive_group(obj, by=self.request.user)


class GroupRestoreView(GroupSection, RestoreView):
    """Restores with the room and teacher locked, so the overlap check is race-safe."""

    def restore_record(self, obj: Group) -> bool:
        return services.restore_group(obj, by=self.request.user)


class GroupCreateView(GroupSection, GroupFormMixin, WriteCreateView):
    pass


class GroupUpdateView(GroupSection, GroupFormMixin, WriteUpdateView):
    show_record_presence = True

    def get_cancel_url(self) -> str:
        return self.object.get_absolute_url()
