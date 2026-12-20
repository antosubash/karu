"""Domain events, the broadcast/cache-invalidation listener and the activity recorder."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from kanban.caching import invalidate_board
from kanban.models import Activity
from kanban.realtime import BoardRealtime
from karu import model, require_app, services_of


@dataclass(frozen=True, slots=True)
class BoardEvent:
    """Base class: something happened on a board; ``socket_id`` identifies the sender's socket."""

    board_id: int
    actor_id: int | None
    payload: dict[str, Any] = field(default_factory=dict)
    socket_id: str | None = None
    name: str = "board.changed"


@dataclass(frozen=True, slots=True)
class CardCreated(BoardEvent):
    name: str = "card.created"


@dataclass(frozen=True, slots=True)
class CardUpdated(BoardEvent):
    name: str = "card.updated"


@dataclass(frozen=True, slots=True)
class CardMoved(BoardEvent):
    name: str = "card.moved"


@dataclass(frozen=True, slots=True)
class CardArchived(BoardEvent):
    name: str = "card.archived"


@dataclass(frozen=True, slots=True)
class CardRestored(BoardEvent):
    name: str = "card.restored"


@dataclass(frozen=True, slots=True)
class CommentAdded(BoardEvent):
    name: str = "comment.added"


@dataclass(frozen=True, slots=True)
class MemberJoined(BoardEvent):
    name: str = "member.joined"


async def on_board_event(event: BoardEvent) -> None:
    """Invalidate the shared cache first, then push to every other viewer of the board."""
    await invalidate_board(event.board_id)
    await services_of(BoardRealtime).publish(
        event.board_id,
        event.name,
        {**event.payload, "actor_id": event.actor_id},
        sender_socket=event.socket_id,
    )


async def record_activity(
    board_id: int,
    user_id: int | None,
    action: str,
    subject: Any,
    morph: str,
    meta: dict[str, Any] | None = None,
) -> Activity:
    """Persist an activity row whose subject is a card or the board itself (morph)."""
    return await model.create(
        Activity,
        {
            "board_id": board_id,
            "user_id": user_id,
            "action": action,
            "subject_type": morph,
            "subject_id": subject.id,
            "meta": meta,
        },
        db=require_app("kanban").db,
    )


LISTENERS = ((BoardEvent, on_board_event),)
