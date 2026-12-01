from ipaddress import ip_address

from django.utils.encoding import force_str

from .models import AuditEvent, EventKind


def record_event(kind: EventKind, request, *, user=None, target="", username="", details=None):
    try:
        ip = str(ip_address(request.META.get("REMOTE_ADDR"))) if request else None
    except ValueError:
        ip = None
    return AuditEvent.objects.create(
        kind=kind,
        user=user,
        ip=ip,
        target=target[:255],
        username_tried=username[:150],
        details=details or {},
    )


def username_text(value) -> str:
    return force_str(value or "", errors="replace").replace("\x00", "")[:150]
