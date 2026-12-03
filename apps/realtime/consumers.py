import json
from uuid import uuid4

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.contrib.auth import HASH_SESSION_KEY, SESSION_KEY, get_user_model
from django.utils.crypto import constant_time_compare

from .presence import update_room
from .topics import can_access_topic


class PageConsumer(AsyncJsonWebsocketConsumer):
    member = None
    joined = False

    async def connect(self):
        self.topic = self.scope["url_route"]["kwargs"]["topic"]
        self.seat = uuid4().hex
        if not await self.current_user():
            await self.close(code=4403)
            return
        await self.channel_layer.group_add(self.topic, self.channel_name)
        self.joined = True
        await self.accept()

    @database_sync_to_async
    def current_user(self):
        initial = self.scope["user"]
        if not initial.is_authenticated:
            return None
        session = self.scope.get("session")
        session_data = session.load() if session is not None else None
        if session_data is not None and session_data.get(SESSION_KEY) != str(initial.pk):
            return None
        user = get_user_model().objects.filter(pk=initial.pk).first()
        if not user or not can_access_topic(user, self.topic):
            return None
        if session_data is not None and not constant_time_compare(
            session_data.get(HASH_SESSION_KEY, ""), user.get_session_auth_hash()
        ):
            return None
        return user

    async def disconnect(self, code):
        if self.joined:
            await self.channel_layer.group_discard(self.topic, self.channel_name)
        if self.member:
            await update_room(self.topic, previous=self.member)
            await self.channel_layer.group_send(self.topic, {"type": "presence.changed"})

    async def receive_json(self, content, **kwargs):
        if not isinstance(content, dict):
            return
        action = content.get("action")
        if action not in ("join", "ping", "editing", "viewing"):
            return
        user = await self.current_user()
        if user is None:
            await self.close(code=4403)
            return
        if action == "ping":
            await self.channel_layer.group_add(self.topic, self.channel_name)
            if not self.member:
                return
        member = (
            self.member
            if action == "ping"
            else json.dumps(
                {
                    "seat": self.seat,
                    "id": str(user.pk),
                    "name": str(user),
                    "editing": action == "editing",
                    "attendance": action == "editing" and content.get("area") == "attendance",
                }
            )
        )
        members = await update_room(self.topic, previous=self.member, current=member)
        self.member = member
        if action == "ping":
            await self.send_presence(user, members)
        else:
            await self.channel_layer.group_send(self.topic, {"type": "presence.changed"})

    async def presence_changed(self, event):
        if not self.member:
            return
        user = await self.current_user()
        if user is None:
            await self.close(code=4403)
            return
        # ASSUMPTION(Q-22): page access also grants access to its presence roster.
        await self.send_presence(user, await update_room(self.topic))

    async def send_presence(self, user, members):
        people = {}
        for member in members:
            if member["id"] != str(user.pk):
                person = {
                    "name": member["name"],
                    "editing": member["editing"],
                    "attendance": member["attendance"],
                }
                if person["editing"] or member["id"] not in people:
                    people[member["id"]] = person
        await self.send_json({"type": "presence", "people": list(people.values())})

    async def record_changed(self, event):
        if not await self.current_user():
            await self.close(code=4403)
            return
        await self.send_json(
            {
                "type": "changed",
                "topic": event["topic"],
                "kind": event["kind"],
                "origin": event.get("origin", ""),
            }
        )
