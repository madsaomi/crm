from django.db import transaction


@transaction.atomic
def restore_record(record, *, by) -> bool:
    """Reload under a lock before restoring a row with only model-level rules."""
    current = type(record).all_objects.select_for_update().filter(pk=record.pk).first()
    return current.restore(by=by) if current is not None else False
