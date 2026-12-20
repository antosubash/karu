"""Card JSON API: create / patch / move (optimistic concurrency) / archive / restore."""

from __future__ import annotations

from typing import Any

from kanban.auth import current_user
from kanban.events import (
    CardArchived,
    CardCreated,
    CardMoved,
    CardRestored,
    CardUpdated,
    record_activity,
)
from kanban.forms import CardForm, CardPatch, MoveForm
from kanban.handlers.common import card_dict, load_board, load_card, sender_socket
from kanban.models import Board, Card, Column
from karu import model, require_app
from karu.validation import Exists, field, validate_request
from karu.web import Request, Response, created
from karu.web import json as json_response


def conflict(card: Card, message: str = "Card was modified by someone else.") -> Response:
    """409 body carries the server's current card so the client can rebase."""
    return json_response(
        {"error": "conflict", "message": message, "current": card_dict(card)}, status=409
    )


async def _next_position(column_id: int) -> int:
    top = (
        await require_app("kanban")
        .db.table("cards")
        .where("column_id", column_id)
        .where_null("deleted_at")
        .max("position")
    )
    return 0 if top is None else int(top) + 1


async def _column_of(board: Board, column_id: int) -> Column | None:
    return await model.query(Column).where("board_id", board.id).where("id", column_id).first()


async def index(r: Request) -> Response:
    board = await load_board(r)
    cards = (
        await model.query(Card)
        .where("board_id", board.id)
        .order_by("position")
        .with_("assignee")
        .get()
    )
    return json_response({"cards": [card_dict(c) for c in cards]})


async def store(r: Request) -> Response:
    board = await load_board(r, write=True)
    form = await validate_request(
        r, CardForm, field("column_id", Exists("columns", "id", where={"board_id": board.id}))
    )
    user = current_user()
    async with require_app("kanban").db.transaction():
        card = await model.create(
            Card,
            {
                "board_id": board.id,
                "column_id": form.column_id,
                "title": form.title,
                "description": form.description.value_or(None),
                "assignee_id": form.assignee_id.value_or(None),
                "position": await _next_position(form.column_id),
            },
        )
        await record_activity(
            int(board.id or 0), user.id, "card.created", card, "card", {"title": card.title}
        )
    payload = card_dict(card)
    await require_app("kanban").events.dispatch(
        CardCreated(int(board.id or 0), user.id, {"card": payload}, sender_socket(r))
    )
    return created(payload)


async def update(r: Request) -> Response:
    board = await load_board(r, write=True)
    card = await load_card(r, board)
    form = await validate_request(r, CardPatch)
    changes: dict[str, Any] = {}
    for name in ("title", "description", "assignee_id"):
        item = getattr(form, name)
        if item.is_set:
            changes[name] = item.value
    user = current_user()
    db = require_app("kanban").db
    async with db.transaction():
        changes["version"] = form.version + 1
        won = await (
            db.table("cards")
            .where("id", card.id)
            .where("version", form.version)
            .where_null("deleted_at")
            .update(changes)
        )
        if not won:
            return conflict(await model.fresh(card) or card)
        await record_activity(
            int(board.id or 0), user.id, "card.updated", card, "card", {"fields": sorted(changes)}
        )
    fresh = await model.refresh(card)
    payload = card_dict(fresh)
    await require_app("kanban").events.dispatch(
        CardUpdated(int(board.id or 0), user.id, {"card": payload}, sender_socket(r))
    )
    return json_response(payload)


async def move(r: Request) -> Response:
    """Compare-and-swap on ``version``: a stale client gets 409 + the current card."""
    board = await load_board(r, write=True)
    card = await load_card(r, board)
    form = await validate_request(r, MoveForm)
    target = await _column_of(board, form.column_id)
    if target is None:
        return json_response({"error": "invalid column"}, status=422)
    user = current_user()
    db = require_app("kanban").db
    origin = card.column_id
    async with db.transaction():
        won = await (
            db.table("cards")
            .where("id", card.id)
            .where("version", form.version)
            .where_null("deleted_at")
            .update(
                {
                    "column_id": form.column_id,
                    "position": form.position,
                    "version": form.version + 1,
                }
            )
        )
        if not won:
            return conflict(await model.fresh(card) or card)
        await db.exec(
            "UPDATE cards SET position = position + 1 WHERE column_id = :c AND position >= :p"
            " AND id != :id AND deleted_at IS NULL",
            {"c": form.column_id, "p": form.position, "id": card.id},
        )
        await record_activity(
            int(board.id or 0),
            user.id,
            "card.moved",
            card,
            "card",
            {"from": origin, "to": form.column_id, "position": form.position},
        )
    fresh = await model.refresh(card)
    payload = card_dict(fresh)
    await require_app("kanban").events.dispatch(
        CardMoved(
            int(board.id or 0),
            user.id,
            {"card": payload, "from_column_id": origin},
            sender_socket(r),
        )
    )
    return json_response(payload)


async def archive(r: Request) -> Response:
    board = await load_board(r, write=True)
    card = await load_card(r, board)
    user = current_user()
    async with require_app("kanban").db.transaction():
        await model.delete(card)
        await record_activity(int(board.id or 0), user.id, "card.archived", card, "card")
    await require_app("kanban").events.dispatch(
        CardArchived(int(board.id or 0), user.id, {"card_id": card.id}, sender_socket(r))
    )
    return json_response({"archived": True, "id": card.id})


async def restore(r: Request) -> Response:
    board = await load_board(r, write=True)
    card = await load_card(r, board, trashed=True)
    user = current_user()
    async with require_app("kanban").db.transaction():
        restored = await model.restore(card)
        await record_activity(int(board.id or 0), user.id, "card.restored", restored, "card")
    payload = card_dict(restored)
    await require_app("kanban").events.dispatch(
        CardRestored(int(board.id or 0), user.id, {"card": payload}, sender_socket(r))
    )
    return json_response(payload)


async def summary(r: Request) -> Response:
    """Cached (Redis, stale-while-revalidate) board counters + the shared revision number."""
    from kanban.caching import board_rev, board_summary

    board = await load_board(r)
    board_id = int(board.id or 0)
    return json_response(
        {
            "summary": await board_summary(board_id),
            "rev": await board_rev(board_id),
            "node": require_app("kanban").env.string("KANBAN_NODE", "node"),
        }
    )
