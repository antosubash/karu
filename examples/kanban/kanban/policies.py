"""Authorization policies: only board members may see or modify a board."""

from __future__ import annotations

from kanban.models import Board, User
from karu._internal.scope import require_app
from karu.auth import Ability, Decision, allow, deny, deny_as_not_found


async def membership_role(board_id: int, user_id: int) -> str | None:
    """Return the member's role on a board (``owner`` / ``member``) or ``None``."""
    row = (
        await require_app("kanban.policies")
        .db.table("board_user")
        .where("board_id", board_id)
        .where("user_id", user_id)
        .first()
    )
    return None if row is None else str(row["role"])


async def _view(user: User, board: Board) -> Decision:
    if (
        user.id is not None
        and board.id is not None
        and await membership_role(board.id, user.id) is not None
    ):
        return allow()
    # Non-members must not learn that the board exists.
    return deny_as_not_found("Board not found.")


async def _manage(user: User, board: Board) -> Decision:
    if user.id is not None and board.id is not None:
        role = await membership_role(board.id, user.id)
        if role == "owner":
            return allow()
        if role is not None:
            return deny("Only the board owner can do that.")
    return deny_as_not_found("Board not found.")


view_board = Ability[User](_view, user_type=User, name="board.view")
edit_board = Ability[User](_view, user_type=User, name="board.edit")
manage_board = Ability[User](_manage, user_type=User, name="board.manage")

__all__ = ["edit_board", "manage_board", "membership_role", "view_board"]
