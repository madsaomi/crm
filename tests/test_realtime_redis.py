"""The realtime layer on Redis, the backend production uses.

The rest of the realtime tests run on the in-memory layer (config.settings.test);
this one switches to Redis when it is reachable and checks that an invalidation
published by the CRM reaches a subscriber group.
"""

import os
import uuid

import pytest
from asgiref.sync import async_to_sync
from channels.layers import channel_layers, get_channel_layer

from apps.realtime.publish import notify_changes


@pytest.fixture
def redis_layer(settings):
    url = os.environ.get("REDIS_URL") or "redis://127.0.0.1:6379/0"
    try:
        import redis

        redis.Redis.from_url(url).ping()
    except Exception:  # noqa: BLE001 - any connection problem means "no Redis here"
        pytest.skip(f"Redis is not reachable at {url}")
    settings.CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels_redis.core.RedisChannelLayer",
            "CONFIG": {"hosts": [url]},
        }
    }
    channel_layers.backends.clear()  # drop the in-memory layer cached earlier
    try:
        yield get_channel_layer()
    finally:
        channel_layers.backends.clear()


@pytest.mark.django_db
def test_redis_carries_an_invalidation_to_a_subscriber(
    redis_layer, django_capture_on_commit_callbacks
):
    layer = redis_layer
    group = f"test.group.{uuid.uuid4().hex}"
    channel = async_to_sync(layer.new_channel)()
    async_to_sync(layer.group_add)(group, channel)
    try:
        with django_capture_on_commit_callbacks(execute=True):
            notify_changes([group], by=None, kind="redis-check")
        message = async_to_sync(layer.receive)(channel)
    finally:
        async_to_sync(layer.group_discard)(group, channel)

    assert message["type"] == "record.changed"
    assert message["topic"] == group
    assert message["kind"] == "redis-check"
