"""Board invitations: owner sends a signed link by mail; the invitee accepts it."""

from __future__ import annotations

from kanban.auth import current_user
from kanban.events import MemberJoined, record_activity
from kanban.forms import InviteForm
from kanban.handlers.common import load_board
from kanban.mail import InviteMail, signed_invite_url
from kanban.models import Board
from karu import inertia, model, require_app
from karu.validation import validate_request
from karu.web import Request, Response, abort, redirect


async def send(r: Request) -> Response:
    board = await load_board(r, manage=True)
    form = await validate_request(r, InviteForm)
    user = current_user()
    url = signed_invite_url(int(board.id or 0), form.email.lower())
    await require_app("kanban").mail.send(
        InviteMail(board_name=board.name, inviter=user.name, email=form.email.lower(), url=url)
    )
    inertia.flash("status", f"Invitation sent to {form.email}.", r=r)
    return redirect(require_app("kanban").urls.route("boards.show", board.id), status=303)


async def accept(r: Request) -> Response:
    """``ValidateSignature`` + ``Authenticate`` guard this route; email must match the invite."""
    board = await model.from_route(Board, r)
    user = current_user()
    if user.email.lower() != r.query_params.get("email", "").lower():
        return abort(403, "This invitation was issued to a different email address.")
    db = require_app("kanban").db
    already = (
        await db.table("board_user").where("board_id", board.id).where("user_id", user.id).exists()
    )
    if not already:
        await model.attach(board, user, pivot={"role": "member"}, relation="members")
        await record_activity(int(board.id or 0), user.id, "member.joined", board, "board")
        await require_app("kanban").events.dispatch(
            MemberJoined(int(board.id or 0), user.id, {"user": {"id": user.id, "name": user.name}})
        )
    inertia.flash("status", f"You joined “{board.name}”.", r=r)
    return redirect(require_app("kanban").urls.route("boards.show", board.id), status=303)
