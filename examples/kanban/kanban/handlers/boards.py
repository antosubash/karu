"""Board pages (Inertia): index, show, create, rename, delete and the archived-cards list."""

from __future__ import annotations

import secrets
from typing import Any

from kanban.auth import current_user
from kanban.caching import board_rev, board_summary
from kanban.forms import BoardForm
from kanban.handlers.common import card_dict, load_board
from kanban.models import Activity, Board, Card, Column
from kanban.realtime import BoardRealtime
from karu import inertia, model, require_app, services_of
from karu import str as kstr
from karu.head import Head, jsonld
from karu.inertia import defer
from karu.validation import validate_request
from karu.web import Request, Response, redirect

DEFAULT_COLUMNS = ("To do", "Doing", "Done")
PER_PAGE = 9


def _page(r: Request, default: int = 1) -> int:
    raw = r.query_params.get("page", "")
    return max(1, int(raw)) if raw.isdigit() else default


async def index(r: Request) -> Response:
    """Boards the user belongs to: many-to-many query + eager loads + pagination."""
    user = current_user()
    paginator = (
        await model.related(user, Board, relation="boards")
        .with_("owner")
        .with_count("cards")
        .latest("id")
        .paginate(page=_page(r), per_page=PER_PAGE)
    )
    boards = [
        {
            "id": b.id,
            "name": b.name,
            "slug": b.slug,
            "description": b.description,
            "owner": b.owner.name if b.owner else None,
            "cards": model.aggregate(b, "cards_count"),
        }
        for b in paginator.items
    ]
    head = Head(r.app.head_config).title("Your boards").description("Boards you collaborate on.")
    return await inertia.render(
        "Boards/Index",
        {"boards": boards, "pagination": {**paginator.to_dict(), "items": None}},
        r=r,
        head=head,
    )


async def _activity(board_id: int) -> list[dict[str, Any]]:
    rows = await model.query(Activity).where("board_id", board_id).latest("id").limit(15).get()
    return [{"id": a.id, "action": a.action, "user_id": a.user_id, "meta": a.meta} for a in rows]


async def show(r: Request) -> Response:
    board = await load_board(r)
    columns = await (
        model.query(Column)
        .where("board_id", board.id)
        .order_by("position")
        .with_("cards.assignee")
        .get()
    )
    await model.load(board, "members", "owner")
    board_id = int(board.id or 0)
    props = {
        "board": {
            "id": board.id,
            "name": board.name,
            "slug": board.slug,
            "description": board.description,
        },
        "columns": [
            {
                "id": c.id,
                "name": c.name,
                "cards": [
                    card_dict(card) for card in sorted(c.cards or [], key=lambda x: x.position)
                ],
            }
            for c in columns
        ],
        "members": [
            {"id": m.id, "name": m.name, "role": model.pivot(m)["role"]} for m in board.members
        ],
        "presence": services_of(BoardRealtime).members(board_id),
        "rev": await board_rev(board_id),
        "ws_path": f"/ws/boards/{board_id}",
        "summary": defer(lambda: board_summary(board_id)),
        "activity": defer(lambda: _activity(board_id)),
    }
    url = require_app("kanban").urls.route("boards.show", board_id)
    head = (
        Head(r.app.head_config)
        .title(board.name)
        .description(board.description or f"Kanban board {board.name}")
        .canonical(url)
        .json_ld(jsonld.breadcrumb_list([("Boards", "/boards"), (board.name, url)]))
    )
    return await inertia.render("Boards/Show", props, r=r, head=head)


async def store(r: Request) -> Response:
    form = await validate_request(r, BoardForm)
    user = current_user()
    slug = f"{kstr.slug(form.name) or 'board'}-{secrets.token_hex(3)}"
    async with require_app("kanban").db.transaction():
        board = await model.create(
            Board,
            {
                "owner_id": user.id,
                "name": form.name,
                "slug": slug,
                "description": form.description.value_or(None),
            },
        )
        await model.attach(board, user, pivot={"role": "owner"}, relation="members")
        for position, name in enumerate(DEFAULT_COLUMNS):
            await model.create(Column, {"board_id": board.id, "name": name, "position": position})
    inertia.flash("status", f"Board “{board.name}” created.", r=r)
    return redirect(require_app("kanban").urls.route("boards.show", board.id), status=303)


async def update(r: Request) -> Response:
    board = await load_board(r, manage=True)
    form = await validate_request(r, BoardForm)
    data: dict[str, Any] = {"name": form.name}
    if form.description.is_set:
        data["description"] = form.description.value
    await model.update(board, data)
    inertia.flash("status", "Board updated.", r=r)
    return redirect(require_app("kanban").urls.route("boards.show", board.id), status=303)


async def destroy(r: Request) -> Response:
    board = await load_board(r, manage=True)
    await model.delete(board, force=True)
    inertia.flash("status", "Board deleted.", r=r)
    return redirect("/boards", status=303)


async def archived(r: Request) -> Response:
    """Soft-deleted cards (``only_trashed``) with offset pagination."""
    board = await load_board(r)
    paginator = await (
        model.query(Card)
        .only_trashed()
        .where("board_id", board.id)
        .order_by("deleted_at", "desc")
        .paginate(page=_page(r), per_page=10)
    )
    return await inertia.render(
        "Boards/Archived",
        {
            "board": {"id": board.id, "name": board.name},
            "cards": [card_dict(c) for c in paginator.items],
            "pagination": {**paginator.to_dict(), "items": None},
        },
        r=r,
        head=Head(r.app.head_config).title(f"{board.name} · archived").robots("noindex"),
    )
