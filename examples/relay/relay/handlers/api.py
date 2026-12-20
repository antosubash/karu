"""JSON API: users, rooms, messages (encrypted at rest), presence, webhooks, integrations."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, Field, HttpUrl

from karu import db, model, services_of
from karu import str as karu_str
from karu.auth import authorize
from karu.crypt import Encrypted
from karu.validation import Sometimes, Unique, field, validate_request
from karu.web import Request, Response, abort, created, json
from relay.auth import actor, can_post_to_room, can_view_room, issue_token
from relay.bridge import Bridge
from relay.chat import post_message
from relay.models import Integration, Message, Room, User, Webhook

__all__ = [
    "create_integration",
    "create_room",
    "create_webhook",
    "join_room",
    "list_messages",
    "notify_user",
    "presence",
    "register",
    "send_message",
]

Slug = Annotated[str, Field(pattern=r"^[a-z0-9-]{2,64}$")]


class RegisterUser(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=120)]
    email: Annotated[str, Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=255)]


class CreateRoom(BaseModel):
    slug: Slug
    name: Annotated[str, Field(min_length=1, max_length=120)]
    is_private: Sometimes[bool]


class SendMessage(BaseModel):
    body: Annotated[str, Field(min_length=1, max_length=4000)]


class CreateWebhook(BaseModel):
    url: HttpUrl


class CreateIntegration(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=120)]


class Notify(BaseModel):
    title: Annotated[str, Field(min_length=1, max_length=200)]


async def _room(r: Request) -> Room:
    return await model.query(Room).where("slug", r.path_value("slug")).first_or_fail()


async def register(r: Request) -> Response:
    data = await validate_request(r, RegisterUser, field("email", Unique("users", "email")))
    raw, hashed = issue_token()
    user = await model.create(
        User, {"name": data.name, "email": data.email.lower(), "api_token_hash": hashed}
    )
    return created({"id": user.id, "name": user.name, "token": raw})


async def create_room(r: Request) -> Response:
    data = await validate_request(r, CreateRoom, field("slug", Unique("rooms", "slug")))
    me = actor()
    private = data.is_private.value if data.is_private.is_set else False
    room = await model.create(
        Room, {"slug": data.slug, "name": data.name, "is_private": private, "owner_id": me.id}
    )
    await db.table("room_user").insert({"room_id": room.id, "user_id": me.id})
    return created({"id": room.id, "slug": room.slug, "channel": room.channel})


async def join_room(r: Request) -> Response:
    room = await _room(r)
    await authorize(can_view_room, room)
    me = actor()
    exists = await db.table("room_user").where("room_id", room.id).where("user_id", me.id).exists()
    if not exists:
        await db.table("room_user").insert({"room_id": room.id, "user_id": me.id})
    return json({"room": room.slug, "channel": room.channel, "joined": not exists})


async def send_message(r: Request) -> Response:
    room = await _room(r)
    await authorize(can_post_to_room, room)
    data = await validate_request(r, SendMessage)
    msg = await post_message(room, data.body, user=actor())
    return created({"id": msg.id, "seq": msg.seq})


async def list_messages(r: Request) -> Response:
    room = await _room(r)
    await authorize(can_view_room, room)
    page = await (
        model.query(Message)
        .where("room_id", room.id)
        .cursor_paginate(direction="desc", cursor=r.query_params.get("cursor"), per_page=50)
    )
    return json(
        {
            "data": [m.to_public() for m in page.items],
            "next_cursor": page.next_cursor,
            "has_more": page.has_more,
        }
    )


async def presence(r: Request) -> Response:
    room = await _room(r)
    await authorize(can_view_room, room)
    members = await services_of(Bridge).members(room.channel)
    return json({"channel": room.channel, "members": members})


async def create_webhook(r: Request) -> Response:
    room = await _room(r)
    await authorize(can_post_to_room, room)
    data = await validate_request(r, CreateWebhook)
    secret = karu_str.random(48)
    hook = await model.create(
        Webhook, {"room_id": room.id, "url": str(data.url), "secret": Encrypted(secret)}
    )
    return created({"id": hook.id, "url": hook.url, "secret": secret})


async def create_integration(r: Request) -> Response:
    room = await _room(r)
    await authorize(can_post_to_room, room)
    data = await validate_request(r, CreateIntegration)
    secret = karu_str.random(48)
    integ = await model.create(
        Integration, {"room_id": room.id, "name": data.name, "secret": Encrypted(secret)}
    )
    url = r.app.urls.temporary_signed_route("hooks.inbound", 30 * 24 * 3600, integration=integ.id)
    return created({"id": integ.id, "url": url, "secret": secret})


async def notify_user(r: Request) -> Response:
    """Push to ``private-user.{id}`` on whichever node(s) that user is connected to."""
    target = r.path_int("user")
    if await model.find(User, target) is None:
        return abort(404, "unknown user")
    data = await validate_request(r, Notify)
    seq = await services_of(Bridge).publish(
        f"private-user.{target}", "notification", {"title": data.title, "from": actor().name}
    )
    return json({"seq": seq})
