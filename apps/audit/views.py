from datetime import timedelta

from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.formats import date_format
from django.utils.text import capfirst
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.generic import TemplateView

from apps.accounts.roles import Role
from apps.ui.history import EMPTY
from apps.ui.listing import Column, RowAction, render_row
from apps.ui.views import (
    ReadRequiredMixin,
    RestoreView,
    ScreenMixin,
    SectionAccessMixin,
    redirect_back,
)

from .auth import login_key, unlock
from .forms import JournalFiltersForm, TrashFiltersForm
from .journal import JournalFilters, journal_page
from .models import AuditEvent, EventKind, LoginGuard
from .sources import DateRange, archive_models, record_url
from .trash import restore_archived, trash_page


def _local(at):
    return date_format(timezone.localtime(at), "d.m.Y H:i:s")


def _journal_actions(rows):
    keys = {
        login_key(row.event.username_tried)
        for row in rows
        if row.event and row.event.kind == EventKind.LOCKED
    }
    if not keys:
        return ()
    locked = {
        key: until.isoformat()
        for key, until in LoginGuard.objects.filter(
            key__in=keys, locked_until__gt=timezone.now()
        ).values_list("key", "locked_until")
    }
    if not locked:
        return ()
    return (
        RowAction(
            label=_("Unlock sign-in"),
            url_name="audit:unlock",
            method="post",
            confirm=_("Unlock sign-in for this username?"),
            visible=lambda row, user: (
                row.event is not None
                and row.event.kind == EventKind.LOCKED
                and locked.get(login_key(row.event.username_tried), "")
                == row.event.details.get("locked_until")
            ),
        ),
    )


class AuditSection(SectionAccessMixin, ScreenMixin):
    section_key = "audit"
    nav_template = "audit/nav.html"
    read_roles = (Role.ADMIN,)


class AuditPage(AuditSection, ReadRequiredMixin, TemplateView):
    template_name = "audit/list.html"
    size = 25

    def default_dates(self):
        return {}

    def row_actions(self, rows):
        return ()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        query = self.request.GET.copy()
        raw_page = query.pop("page", ["1"])[-1]
        try:
            page = int(raw_page)
        except ValueError as exc:
            raise Http404 from exc
        if not 1 <= page <= 2**31 - 1:
            raise Http404

        data = query.copy()
        if "date_from" not in data and "date_to" not in data:
            data.update(self.default_dates())
        form = self.form_class(data)
        rows, has_next = [], False
        if form.is_valid():
            cleaned = form.cleaned_data
            dates = DateRange(cleaned.get("date_from"), cleaned.get("date_to"))
            rows, has_next = self.get_rows(dates, cleaned, (page - 1) * self.size)
            if page > 1 and not rows:
                raise Http404
        actions = self.row_actions(rows)

        def link(number):
            return f"?{query.urlencode()}&page={number}" if query else f"?page={number}"

        context.update(
            page_title=self.title,
            filter_form=form,
            columns=self.columns,
            rows=[render_row(row, self.columns, actions, self.request.user) for row in rows],
            has_actions=bool(actions),
            querystring=query.urlencode(),
            is_filtered=bool(query),
            empty_text=self.empty_text,
            previous_url=link(page - 1) if page > 1 else None,
            next_url=link(page + 1) if has_next else None,
        )
        return context


class JournalView(AuditPage):
    list_url_name = "audit:journal"
    nav_key = "journal"
    title = _("Audit log")
    form_class = JournalFiltersForm
    empty_text = _("There are no entries for these dates.")
    columns = (
        Column(label=_("When"), value=lambda row: _local(row.at)),
        Column(label=_("Staff member"), value=lambda row: row.actor or _("System")),
        Column(label=_("Action"), value="action"),
        Column(label=_("Section"), value="section"),
        Column(label=_("Record"), value=lambda row: row.target or EMPTY, link=lambda row: row.url),
        Column(
            label=_("Details"), value=lambda row: row, template_name="audit/journal_details.html"
        ),
    )

    def default_dates(self):
        today = timezone.localdate()
        return {"date_from": (today - timedelta(days=6)).isoformat(), "date_to": today.isoformat()}

    def get_rows(self, dates, data, offset):
        filters = JournalFilters(dates, data.get("actor"), data["action"], data["section"])
        return journal_page(self.request.user, filters, offset, self.size)

    def row_actions(self, rows):
        return _journal_actions(rows)


class TrashView(AuditPage):
    list_url_name = "audit:trash"
    nav_key = "trash"
    title = _("Trash")
    form_class = TrashFiltersForm
    empty_text = _("The trash is empty.")
    columns = (
        Column(label=_("Archived at"), value=lambda row: _local(row.archived_at)),
        Column(label=_("Archived by"), value=lambda row: row.archived_by or _("System")),
        Column(label=_("Section"), value=lambda row: capfirst(row._meta.verbose_name)),
        Column(label=_("Record"), value=str, link=record_url),
    )

    def get_rows(self, dates, data, offset):
        return trash_page(dates, data["section"], offset, self.size)

    def row_actions(self, rows):
        return (
            RowAction(
                label=_("Restore"),
                url_for=lambda row: reverse("audit:restore", args=[row._meta.label_lower, row.pk]),
                method="post",
                confirm=_("Restore this record from the archive?"),
            ),
        )


class TrashRestoreView(AuditSection, RestoreView):
    list_url_name = "audit:trash"

    def get_queryset(self):
        try:
            model = archive_models()[self.kwargs["section"]]
        except KeyError as exc:
            raise Http404 from exc
        return model.all_objects.all()

    def restore_record(self, obj):
        return restore_archived(obj, by=self.request.user)

    def get_next_url(self):
        return None


class UnlockView(AuditSection, ReadRequiredMixin, View):
    http_method_names = ["post"]

    def post(self, request, pk):
        event = get_object_or_404(AuditEvent.objects, pk=pk, kind=EventKind.LOCKED)
        locked_until = event.details.get("locked_until")
        if locked_until and unlock(event.username_tried, parse_datetime(locked_until)):
            messages.success(request, _("Sign-in unlocked."))
        return redirect_back(request, reverse("audit:journal"))
