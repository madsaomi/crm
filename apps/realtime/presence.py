"""One expiring seat per connection, shared across Daphne processes via Redis."""

import json
from time import time

from django.conf import settings
from redis.asyncio import Redis

TTL = 60
_test_rooms: dict[str, dict[str, float]] = {}


async def update_room(
    topic: str, *, previous: str | None = None, current: str | None = None
) -> list[dict]:
    now = time()
    if settings.REDIS_URL:
        key = f"crm.presence.{topic}"
        async with Redis.from_url(settings.REDIS_URL) as redis, redis.pipeline() as pipe:
            if previous and previous != current:
                pipe.zrem(key, previous)
            if current:
                pipe.zadd(key, {current: now + TTL})
                pipe.expire(key, TTL)
            pipe.zremrangebyscore(key, "-inf", now)
            pipe.zrange(key, 0, -1)
            members = (await pipe.execute())[-1]
    else:
        room = _test_rooms.setdefault(topic, {})
        if previous:
            room.pop(previous, None)
        if current:
            room[current] = now + TTL
        for member, expiry in list(room.items()):
            if expiry <= now:
                del room[member]
        if not room:
            _test_rooms.pop(topic, None)
        members = room
    return [json.loads(member) for member in members]
