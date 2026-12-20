"""API-token authentication, policies, and channel authorizers for the bridge's ChannelHub."""

from __future__ import annotations

from typing import Any

from karu import model
from karu import str as karu_str
from karu.auth import (
    Ability,
    allows,
    deny_as_not_found,
    hash_remember_token,
    set_current_user,
    via,
)
from karu.auth import user as current_user
from karu.web import Request
from relay.models import Room, User

__all__ = [
    "api_guard",
    "can_post_to_room",
    "can_view_room",
    "issue_token",
    "member_ids",
    "register_channel_authorizers",
    "user_from_token",
]


def issue_token() -> tuple[str, str]:
    """Return ``(raw_token, sha256_hash)``; tokens come from ``secrets`` via ``karu.str``."""
    raw = karu_str.random(40)
    return raw, hash_remember_token(raw)


async def user_from_token(raw: str | None) -> User | None:
    if not raw:
        return None
    return await model.query(User).where("api_token_hash", hash_remember_token(raw)).first()


async def _resolve_request(r: Request) -> User | None:
    return await user_from_token(r.bearer_token())


api_guard = via(_resolve_request)


async def member_ids(room: Room) -> set[int]:
    from karu import db

    rows = await db.table("room_user").where("room_id", room.id).pluck("user_id")
    return {int(x) for x in rows}


async def _view_room(user: User, room: Room) -> Any:
    if not room.is_private or user.id in await member_ids(room):
        return True
    return deny_as_not_found()


async def _post_room(user: User, room: Room) -> bool:
    return user.id in await member_ids(room)


can_view_room = Ability(_view_room, user_type=User, name="room.view")
can_post_to_room = Ability(_post_room, user_type=User, name="room.post")


def register_channel_authorizers(bridge: Any) -> None:
    """Channel patterns follow Pusher/Reverb naming; private/presence fail closed by default."""

    async def room_presence(conn: Any, slug: str) -> dict[str, str] | bool:
        user = getattr(conn, "user", None)
        if user is None:
            return False
        set_current_user(user)
        room = await model.query(Room).where("slug", slug).first()
        if room is None or not await allows(can_post_to_room, room):
            return False
        return user.member_info()

    def private_user(conn: Any, user_id: str) -> bool:
        user = getattr(conn, "user", None)
        return user is not None and str(user.id) == user_id

    bridge.authorize("presence-room.{slug}", room_presence)
    bridge.authorize("private-user.{user_id}", private_user)


def actor() -> User:
    """Current authenticated user (routes are behind ``api_guard``)."""
    found = current_user()
    if not isinstance(found, User):
        raise RuntimeError("api_guard did not bind a User")
    return found
