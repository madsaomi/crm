"""Publish invalidations after commit. HTTP views still serve all record data."""

import asyncio
import logging
from collections.abc import Iterable

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction

from .origin import current_origin

logger = logging.getLogger(__name__)


def notify_changed(topic: str, *, by, kind: str) -> None:
    notify_changes([topic], by=by, kind=kind)


def notify_changes(topics: Iterable[str], *, by, kind: str) -> None:
    """Batch one operation's topics. The actor stays in the database audit log."""
    targets = tuple(dict.fromkeys(topics))
    origin = current_origin()

    async def send():
        layer = get_channel_layer()
        async with asyncio.timeout(2):
            await asyncio.gather(
                *(
                    layer.group_send(
                        topic,
                        {"type": "record.changed", "topic": topic, "kind": kind, "origin": origin},
                    )
                    for topic in targets
                )
            )

    def publish():
        try:
            async_to_sync(send)()
        except Exception:
            logger.exception(
                "Could not publish realtime change (%s) to %d topic(s)", kind, len(targets)
            )

    transaction.on_commit(publish)
