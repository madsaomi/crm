from dataclasses import dataclass
from typing import ClassVar

from django.contrib.auth.base_user import AbstractBaseUser
from django.utils.translation import gettext as _

from apps.groups.schedule_blocks import Block, ScheduleWindow
from apps.groups.weekdays import weekday_date

from .models import CatchUp, CatchUpStatus
from .policy import can_see_catchups


@dataclass(frozen=True, kw_only=True)
class CatchUpBlock(Block):
    kind: ClassVar[str] = "catchup"
    template_name: ClassVar[str] = "catchups/schedule_block.html"
    label: str
    date_label: str | None
    url: str | None


def catchup_blocks(window: ScheduleWindow, reader: AbstractBaseUser) -> list[Block]:
    planned = CatchUp.objects.filter(
        status=CatchUpStatus.PLANNED,
        room__branch_id=window.branch_id,
        date__in=window.dates,
    ).order_by("date", "start_time", "pk")
    can_read = can_see_catchups(reader)
    if can_read:
        planned = planned.select_related("student")

    blocks: list[Block] = []
    for catchup in planned:
        label, url = _("Occupied"), None
        if can_read:
            student = catchup.student
            short_name = student.last_name
            if student.first_name:
                short_name = f"{short_name} {student.first_name[0]}."
            label = _("Catch-up: %(student)s") % {"student": short_name}
            url = f"{student.get_absolute_url()}#student-catchups"
        end = catchup.end_minute
        blocks.append(
            CatchUpBlock(
                room_id=catchup.room_id,
                start=catchup.start_minute,
                end=end,
                time_label=f"{catchup.start_time:%H:%M}–{end // 60:02d}:{end % 60:02d}",
                date_label=weekday_date(catchup.date) if window.several_days else None,
                label=label,
                url=url,
            )
        )
    return blocks
