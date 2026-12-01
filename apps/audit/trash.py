from apps.attendance.models import Attendance, Lesson
from apps.attendance.services import restore_attendance, restore_lesson
from apps.billing.models import Charge, Discount, Payment
from apps.billing.services import restore_charge, restore_discount, restore_payment
from apps.catchups.models import CatchUp
from apps.catchups.services import restore_catchup
from apps.contracts.models import Contract
from apps.contracts.services import restore_contract
from apps.core.archiving import restore_record
from apps.groups.models import Enrollment, Group, RoomBooking
from apps.groups.services import restore_booking, restore_enrollment, restore_group
from apps.waitlist.models import Application
from apps.waitlist.services import restore_application

from .sources import archive_models, merge_page

# These services own cross-record invariants and acquire locks in domain order.
RESTORE_SERVICES = {
    Application: restore_application,
    Attendance: restore_attendance,
    CatchUp: restore_catchup,
    Charge: restore_charge,
    Contract: restore_contract,
    Discount: restore_discount,
    Enrollment: restore_enrollment,
    Group: restore_group,
    Lesson: restore_lesson,
    Payment: restore_payment,
    RoomBooking: restore_booking,
}


def restore_archived(record, *, by) -> bool:
    return RESTORE_SERVICES.get(type(record), restore_record)(record, by=by)


def _source(key, model, dates, limit):
    archived = dates.apply(model.all_objects.archived(), "archived_at")
    for record in (
        archived.select_related()
        .select_related("archived_by")
        .order_by("-archived_at", "-pk")[:limit]
    ):
        yield (record.archived_at, key, record.pk), key, record


def trash_page(dates, section, offset, size):
    sources = (
        _source(key, model, dates, offset + size + 1)
        for key, model in archive_models().items()
        if not section or section == key
    )
    page, has_next = merge_page(sources, offset, size)
    return [record for _, _, record in page], has_next
