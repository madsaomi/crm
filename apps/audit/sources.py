from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from heapq import merge
from itertools import islice

from django.apps import apps
from django.db.models import Model
from django.utils import timezone
from django.utils.text import capfirst
from simple_history.manager import HistoryManager

from apps.core.models import AuditedModel


def history_models() -> dict[str, type[Model]]:
    return {
        model._meta.label_lower: model
        for model in apps.get_models()
        if isinstance(getattr(model, "history", None), HistoryManager)
    }


def archive_models() -> dict[str, type[AuditedModel]]:
    return {
        model._meta.label_lower: model
        for model in apps.get_models()
        if issubclass(model, AuditedModel)
    }


def section_labels(models) -> dict[str, str]:
    return {key: capfirst(model._meta.verbose_name) for key, model in models.items()}


@dataclass(frozen=True)
class DateRange:
    start: date | None = None
    end: date | None = None

    def apply(self, queryset, field):
        if self.start and self.start != date.min:
            queryset = queryset.filter(**{f"{field}__gte": self.midnight(self.start)})
        if self.end:
            if self.end == date.max:
                return queryset
            queryset = queryset.filter(
                **{f"{field}__lt": self.midnight(self.end + timedelta(days=1))}
            )
        return queryset

    @staticmethod
    def midnight(day: date) -> datetime:
        return timezone.make_aware(datetime.combine(day, time.min))


def merge_page(sources, offset: int, size: int):
    """Each source is sorted newest first and already limited to offset + size + 1."""
    rows = list(
        islice(merge(*sources, reverse=True, key=lambda row: row[0]), offset, offset + size + 1)
    )
    return rows[:size], len(rows) > size


def record_url(record):
    get_url = getattr(record, "get_absolute_url", None)
    return get_url() if get_url else None
