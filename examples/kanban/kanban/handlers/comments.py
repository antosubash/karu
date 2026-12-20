"""Comments + activity feed over morph relations (cards and boards share both)."""

from __future__ import annotations

from typing import Any

from kanban.auth import current_user
from kanban.events import CommentAdded, record_activity
from kanban.forms import CommentForm
from kanban.handlers.common import load_board, load_card, sender_socket
from kanban.models import Activity, Board, Card, Comment
from karu import model, require_app
from karu.validation import validate_request
from karu.web import Request, Response, created
from karu.web import json as json_response


def comment_dict(comment: Comment) -> dict[str, Any]:
    author = comment.author
    return {
        "id": comment.id,
        "body": comment.body,
        "on": comment.commentable_type,
        "on_id": comment.commentable_id,
        "author": None if author is None else {"id": author.id, "name": author.name},
    }


async def _store(r: Request, subject: Card | Board, morph: str, board_id: int) -> Response:
    form = await validate_request(r, CommentForm)
    user = current_user()
    async with require_app("kanban").db.transaction():
        comment = await model.create_related(
            subject, Comment, {"user_id": user.id, "body": form.body}, relation="comments"
        )
        await record_activity(board_id, user.id, "comment.added", subject, morph)
    await model.load(comment, "author")
    payload = comment_dict(comment)
    await require_app("kanban").events.dispatch(
        CommentAdded(board_id, user.id, {"comment": payload}, sender_socket(r))
    )
    return created(payload)


async def store_card_comment(r: Request) -> Response:
    board = await load_board(r, write=True)
    card = await load_card(r, board)
    return await _store(r, card, "card", int(board.id or 0))


async def store_board_comment(r: Request) -> Response:
    board = await load_board(r, write=True)
    return await _store(r, board, "board", int(board.id or 0))


async def list_card_comments(r: Request) -> Response:
    board = await load_board(r)
    card = await load_card(r, board, trashed=True)
    comments = (
        await model.related(card, Comment, relation="comments").with_("author").order_by("id").get()
    )
    return json_response({"comments": [comment_dict(c) for c in comments]})


async def activity(r: Request) -> Response:
    """Keyset-paginated activity feed (newest first)."""
    board = await load_board(r)
    page = await (
        model.query(Activity)
        .where("board_id", board.id)
        .cursor_paginate(
            order_column="id", direction="desc", cursor=r.query_params.get("cursor"), per_page=10
        )
    )
    return json_response(page.to_dict() if hasattr(page, "to_dict") else page)
