from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

from django.db.models import Case, CharField, Exists, F, OuterRef, Q, Subquery, Value, When
from django.db.models.lookups import Lookup
from django.utils.translation import gettext_lazy as _

from apps.billing import policy as billing
from apps.catchups import policy as catchups
from apps.contracts import policy as contracts
from apps.groups import policy as groups
from apps.ui.history import (
    Action,
    FieldChange,
    describe_versions,
    historical_fields,
    historical_relations,
)

from .models import AuditEvent, EventKind
from .sources import DateRange, history_models, merge_page, record_url, section_labels

EVENT_SECTIONS = {
    "authentication": _("Sign-in and sign-out"),
    "billing.debtors": _("Debtors"),
}


@dataclass(frozen=True)
class JournalFilters:
    dates: DateRange
    actor: object = None
    action: str = ""
    section: str = ""


@dataclass(frozen=True)
class JournalRow:
    at: datetime
    actor: object
    action: str
    section: str
    target: str
    url: str | None = None
    changes: tuple[FieldChange, ...] = ()
    creation: bool = False
    event: AuditEvent | None = None

    @property
    def pk(self):
        return self.event.pk if self.event else None


class IsDistinctFrom(Lookup):
    """SQL's null-safe inequality (supported by PostgreSQL and SQLite)."""

    lookup_name = "is_distinct_from"

    def as_sql(self, compiler, connection):
        lhs, lhs_params = self.process_lhs(compiler, connection)
        rhs, rhs_params = self.process_rhs(compiler, connection)
        return f"{lhs} IS DISTINCT FROM {rhs}", (*lhs_params, *rhs_params)


def _different_relation(manager, target):
    current = manager.filter(history_id=OuterRef("history_id"))
    prior = manager.filter(history_id=OuterRef("previous_id"))
    prior_keys = manager.filter(history_id=OuterRef(OuterRef("previous_id"))).values(target)
    current_keys = manager.filter(history_id=OuterRef(OuterRef("history_id"))).values(target)
    return Q(Exists(current.exclude(**{f"{target}__in": Subquery(prior_keys)}))) | Q(
        Exists(prior.exclude(**{f"{target}__in": Subquery(current_keys)}))
    )


def _history_page(model, filters, withheld, limit):
    history = model.history.all()
    pk_field = model._meta.pk.attname
    previous = history.filter(
        Q(history_date__lt=OuterRef("history_date"))
        | Q(history_date=OuterRef("history_date"), history_id__lt=OuterRef("history_id")),
        **{pk_field: OuterRef(pk_field)},
    ).order_by("-history_date", "-history_id")
    queryset = filters.dates.apply(history, "history_date")
    if filters.actor:
        queryset = queryset.filter(history_user=filters.actor)
    queryset = queryset.annotate(previous_id=Subquery(previous.values("history_id")[:1]))
    prior = history.filter(history_id=OuterRef("previous_id"))
    actions = [
        When(history_type="-", then=Value(Action.DELETED)),
        When(Q(history_type="+") | Q(previous_id__isnull=True), then=Value(Action.CREATED)),
    ]
    if hasattr(history.model, "archived_at"):
        queryset = queryset.alias(was_archived=Exists(prior.filter(archived_at__isnull=False)))
        actions.extend(
            [
                When(archived_at__isnull=False, was_archived=False, then=Value(Action.ARCHIVED)),
                When(archived_at__isnull=True, was_archived=True, then=Value(Action.RESTORED)),
            ]
        )
    fields = historical_fields(model, withheld)
    different = Q()
    if fields:
        values = [IsDistinctFrom(F(field.attname), OuterRef(field.attname)) for field in fields]
        different |= Q(Exists(prior.filter(Q.create(values, connector=Q.OR))))
    for _field, manager, target in historical_relations(model, withheld):
        different |= _different_relation(manager, target)
    if different:
        actions.append(When(different, then=Value(Action.CHANGED)))
    queryset = queryset.alias(action=Case(*actions, output_field=CharField()))
    queryset = (
        queryset.filter(action=filters.action)
        if filters.action
        else queryset.exclude(action__isnull=True)
    )
    return list(
        queryset.select_related("history_user").order_by("-history_date", "-history_id")[:limit]
    )


def _history_source(key, model, filters, hidden, limit):
    for version in _history_page(model, filters, hidden, limit):
        yield (version.history_date, key, version.history_id), key, version


def _event_source(filters, limit):
    queryset = filters.dates.apply(AuditEvent.objects.select_related("user"), "at")
    if filters.actor:
        queryset = queryset.filter(user=filters.actor)
    if filters.action:
        queryset = queryset.filter(kind=filters.action)
    if filters.section == "authentication":
        queryset = queryset.exclude(kind__in=(EventKind.VIEW, EventKind.EXPORT))
    elif filters.section:
        queryset = queryset.filter(details__section=filters.section)
    for event in queryset.order_by("-at", "-pk")[:limit]:
        yield (event.at, "", event.pk), "", event


def _withheld(user):
    result = defaultdict(set)
    for policy in (billing, catchups, contracts, groups):
        for model, fields in policy.history_withheld_fields(user).items():
            result[model].update(fields)
    return result


def journal_page(user, filters: JournalFilters, offset: int, size: int):
    models = history_models()
    labels = section_labels(models) | EVENT_SECTIONS
    withheld = _withheld(user)
    limit = offset + size + 1
    sources = []
    if filters.action in ("", *EventKind.values):
        sources.append(_event_source(filters, limit))
    if filters.action in ("", *Action):
        sources.extend(
            _history_source(key, model, filters, withheld[model], limit)
            for key, model in models.items()
            if (not filters.section or key == filters.section)
            and (not withheld[model] or historical_fields(model, withheld[model]))
        )
    page, has_next = merge_page(sources, offset, size)

    versions = defaultdict(list)
    link_keys = defaultdict(set)
    for _sort_key, key, item in page:
        if key:
            model = models[key]
            versions[model].append(item)
            link_keys[model].add(getattr(item, model._meta.pk.attname))
        elif item.kind == EventKind.VIEW and (model := models.get(item.details.get("section"))):
            if isinstance(pk := item.details.get("pk"), int):
                link_keys[model].add(pk)
    pairs = {}
    for model, selected in versions.items():
        previous = model.history.in_bulk(row.previous_id for row in selected if row.previous_id)
        pairs[model] = [(row, previous.get(row.previous_id)) for row in selected]
    existing = {
        model: model._base_manager.in_bulk(pks)
        for model, pks in link_keys.items()
        if hasattr(model, "get_absolute_url")
    }
    entries = describe_versions(pairs, withheld)
    rows = []
    for _sort_key, key, item in page:
        if not key:
            section = item.details.get("section", "authentication")
            record = existing.get(models.get(section), {}).get(item.details.get("pk"))
            rows.append(
                JournalRow(
                    item.at,
                    item.user or item.username_tried,
                    item.get_kind_display(),
                    labels.get(section, section),
                    labels.get(section, item.target)
                    if item.kind == EventKind.EXPORT
                    else item.target,
                    record_url(record),
                    event=item,
                )
            )
            continue
        model = models[key]
        entry = entries[model, item.history_id]
        record = existing.get(model, {}).get(getattr(item, model._meta.pk.attname))
        rows.append(
            JournalRow(
                entry.at,
                entry.actor,
                entry.action_label,
                labels[key],
                entry.record_label,
                record_url(record),
                entry.changes,
                entry.is_creation,
            )
        )
    return rows, has_next
