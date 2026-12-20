"""Shared handler helpers: board loading + authorization, sender socket id, serializers."""

from __future__ import annotations

from typing import Any

from kanban.models import Board, Card
from kanban.policies import edit_board, manage_board, view_board
from karu import model
from karu.auth import authorize
from karu.web import Request

SOCKET_HEADER = "x-socket-id"


async def load_board(r: Request, *, manage: bool = False, write: bool = False) -> Board:
    """Resolve ``{board}`` from the route and authorize it (404 for non-members)."""
    board = await model.from_route(Board, r)
    ability = manage_board if manage else (edit_board if write else view_board)
    await authorize(ability, board)
    return board


async def load_card(r: Request, board: Board, *, trashed: bool = False) -> Card:
    """Resolve ``{card}`` scoped to ``board`` (optionally including archived cards)."""
    query = model.query(Card).where("board_id", board.id)
    if trashed:
        query = query.with_trashed()
    return await query.where("id", r.path_int("card")).first_or_fail()


def sender_socket(r: Request) -> str | None:
    """Socket id of the browser tab that issued the request (excluded from the broadcast)."""
    return r.headers.get(SOCKET_HEADER) or None


def card_dict(card: Card) -> dict[str, Any]:
    return {
        "id": card.id,
        "board_id": card.board_id,
        "column_id": card.column_id,
        "assignee_id": card.assignee_id,
        "title": card.title,
        "description": card.description,
        "position": card.position,
        "version": card.version,
        "archived": card.deleted_at is not None,
    }
