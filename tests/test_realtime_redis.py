"""The realtime layer on Redis, the backend production uses.

The rest of the realtime tests run on the in-memory layer (config.settings.test);
these switch to Redis when it is reachable: an invalidation published by the CRM
reaches a subscriber group, and presence seats are shared through Redis.
"""

import json
import os
import time
import uuid

import pytest
from asgiref.sync import async_to_sync
from channels.layers import channel_layers, get_channel_layer

from apps.realtime.presence import update_room
from apps.realtime.publish import notify_changes


@pytest.fixture
def redis_url():
    url = os.environ.get("REDIS_URL") or "redis://127.0.0.1:6379/0"
    try:
        import redis

        redis.Redis.from_url(url).ping()
    except Exception:  # noqa: BLE001 - any connection problem means "no Redis here"
        pytest.skip(f"Redis is not reachable at {url}")
    return url


@pytest.fixture
def redis_layer(settings, redis_url):
    settings.CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels_redis.core.RedisChannelLayer",
            "CONFIG": {"hosts": [redis_url]},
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


def seat(name: str, *, editing: bool = False) -> str:
    return json.dumps(
        {
            "seat": name.lower(),
            "id": name,
            "name": name,
            "editing": editing,
            "attendance": False,
        }
    )


def test_presence_seats_are_shared_through_redis(settings, redis_url):
    import redis

    settings.REDIS_URL = redis_url
    topic = f"test.presence.{uuid.uuid4().hex}"
    key = f"crm.presence.{topic}"
    client = redis.Redis.from_url(redis_url)
    aysulu, bekzod = seat("Aysulu"), seat("Bekzod", editing=True)
    try:
        async_to_sync(update_room)(topic, current=aysulu)
        members = async_to_sync(update_room)(topic, current=bekzod)
        assert {member["name"] for member in members} == {"Aysulu", "Bekzod"}

        # A seat whose TTL ran out is dropped on the next update.
        client.zadd(key, {"stale": time.time() - 1})
        members = async_to_sync(update_room)(topic)
        assert {member["name"] for member in members} == {"Aysulu", "Bekzod"}

        # Leaving removes the seat of that connection.
        members = async_to_sync(update_room)(topic, previous=aysulu)
        assert [member["name"] for member in members] == ["Bekzod"]
    finally:
        client.delete(key)
        client.close()
