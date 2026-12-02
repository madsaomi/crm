"""Groups and contract numbers in the quick search (Ctrl+K, ``apps.ui.search``).

Groups: every word must match the direction, level, teacher or room (a group's
name is derived from them), or be its days («MWF», «TTS») or start hour
(«9», «09:00», «14:30»). A teacher finds only their groups.
Contract numbers («LS5-598»): an enrollment's number leads to its student, for
who may see contract numbers (not teachers).
"""

from __future__ import annotations

import datetime
import re
from functools import reduce
from operator import or_

from django.db.models import Q

from apps.ui.search import SearchHit

from .models import Enrollment, Group
from .policy import visible_groups
from .weekdays import DaysPattern

TIME_WORD = re.compile(r"^(\d{1,2})(?::(\d{2}))?$")

GROUP_FIELDS = (
    "direction__name",
    "level__name",
    "teacher__first_name",
    "teacher__last_name",
    "room__name",
)


def search_groups(user, term: str, limit: int) -> list[SearchHit]:
    condition = Q()
    for word in term.split():
        condition &= _word_condition(word)
    groups = (
        visible_groups(Group.objects.filter(condition), user)
        .select_related("teacher", "level", "room")
        .order_by("start_time", "pk")[:limit]
    )
    return [
        SearchHit(
            title=str(group), url=group.get_absolute_url(), subtitle=group.get_status_display()
        )
        for group in groups
    ]


def _word_condition(word: str) -> Q:
    """A word of the query: a day pattern, a start time, or part of a name."""
    days = {"mwf": DaysPattern.MWF, "tts": DaysPattern.TTS}.get(word.lower())
    if days is not None:
        return Q(weekdays=days.mask)
    if match := TIME_WORD.match(word):
        hour, minute = int(match[1]), match[2]
        if hour < 24:
            if minute is None:
                return Q(start_time__hour=hour)
            if int(minute) < 60:
                return Q(start_time=datetime.time(hour, int(minute)))
    return reduce(or_, (Q(**{f"{field}__icontains": word}) for field in GROUP_FIELDS))


def search_contracts(user, term: str, limit: int) -> list[SearchHit]:
    if not any(ch.isdigit() for ch in term):
        return []
    enrollments = (
        Enrollment.objects.filter(contract_number__icontains=term.replace(" ", ""))
        .select_related("student", "group__teacher", "group__level")
        .order_by("contract_number", "-start_date", "pk")[:limit]
    )
    return [
        SearchHit(
            title=f"{enrollment.contract_number} · {enrollment.student.full_name}",
            url=enrollment.student.get_absolute_url(),
            subtitle=str(enrollment.group),
        )
        for enrollment in enrollments
    ]
