"""Relay persistence models (``@model.dataclass`` over SQLAlchemy Core)."""

from __future__ import annotations

from dataclasses import field
from datetime import datetime
from typing import Annotated

from karu import model
from karu.crypt import Encrypted

__all__ = ["Integration", "Message", "Room", "User", "Webhook"]


@model.dataclass(kw_only=True, slots=True, table="users")
class User(model.Model):
    id: Annotated[int | None, model.pk()] = None
    name: str
    email: str
    api_token_hash: Annotated[str, model.hidden()] = ""
    last_seen_at: datetime | None = None
    digest_sent_at: datetime | None = None
    created_at: Annotated[datetime | None, model.created_at_col()] = None
    updated_at: Annotated[datetime | None, model.updated_at_col()] = None
    rooms: Annotated[list[Room], model.BelongsToMany(table="room_user")] = field(
        default_factory=list, init=False, repr=False
    )

    def auth_id(self) -> int:
        if self.id is None:
            raise ValueError("unsaved user")
        return self.id

    def member_info(self) -> dict[str, str]:
        return {"id": str(self.id), "name": self.name}


@model.dataclass(kw_only=True, slots=True, table="rooms")
class Room(model.Model):
    id: Annotated[int | None, model.pk()] = None
    slug: str
    name: str
    is_private: bool = False
    owner_id: int | None = None
    created_at: Annotated[datetime | None, model.created_at_col()] = None
    updated_at: Annotated[datetime | None, model.updated_at_col()] = None
    members: Annotated[list[User], model.BelongsToMany(table="room_user")] = field(
        default_factory=list, init=False, repr=False
    )
    messages: Annotated[list[Message], model.HasMany(foreign_key="room_id")] = field(
        default_factory=list, init=False, repr=False
    )

    @property
    def channel(self) -> str:
        return f"presence-room.{self.slug}"


@model.dataclass(kw_only=True, slots=True, table="messages")
class Message(model.Model):
    """Chat message; ``body`` is AES-256-GCM encrypted at rest and fails closed in JSON."""

    id: Annotated[int | None, model.pk()] = None
    room_id: int
    user_id: int | None = None
    integration_id: int | None = None
    seq: int | None = None
    body: Annotated[Encrypted[str], model.encrypted()]
    created_at: Annotated[datetime | None, model.created_at_col()] = None
    author: Annotated[User | None, model.BelongsTo(foreign_key="user_id")] = field(
        default=None, init=False, repr=False
    )

    def to_public(self) -> dict[str, object]:
        """Explicit opt-in decryption for API output (``json(message)`` refuses)."""
        return {
            "id": self.id,
            "room_id": self.room_id,
            "user_id": self.user_id,
            "integration_id": self.integration_id,
            "seq": self.seq,
            "body": self.body.value,
            "created_at": self.created_at,
        }


@model.dataclass(kw_only=True, slots=True, table="webhooks")
class Webhook(model.Model):
    id: Annotated[int | None, model.pk()] = None
    room_id: int
    url: str
    secret: Annotated[Encrypted[str], model.encrypted()]
    active: bool = True
    created_at: Annotated[datetime | None, model.created_at_col()] = None
    updated_at: Annotated[datetime | None, model.updated_at_col()] = None


@model.dataclass(kw_only=True, slots=True, table="integrations")
class Integration(model.Model):
    id: Annotated[int | None, model.pk()] = None
    room_id: int
    name: str
    secret: Annotated[Encrypted[str], model.encrypted()]
    created_at: Annotated[datetime | None, model.created_at_col()] = None
    updated_at: Annotated[datetime | None, model.updated_at_col()] = None
