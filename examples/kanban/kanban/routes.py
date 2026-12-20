"""Route tables: named routes, groups, middleware stacks and the WebSocket endpoint."""

from __future__ import annotations

from pathlib import Path

from kanban.auth import AuthService
from kanban.handlers import auth, boards, cards, comments, invites, pages
from kanban.realtime import board_socket
from karu.auth import Authenticate, RedirectIfAuthenticated
from karu.inertia import InertiaMiddleware
from karu.middleware import MiddlewareStacks, ValidateSignature
from karu.rate import Throttle
from karu.routing import Router
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken
from karu.vite import build_asset_handler

PUBLIC = Path(__file__).resolve().parent.parent / "public"


def configure_middleware(stacks: MiddlewareStacks) -> None:
    """The ``web`` stack: encrypted cookies → session → Inertia → CSRF (order matters)."""
    stacks.web.append(
        EncryptCookies(), StartSession(), InertiaMiddleware(render_errors=True), ValidateCSRFToken()
    )


def web(router: Router, auth_service: AuthService) -> None:
    guard = auth_service.guard
    optional = auth_service.optional()
    router.get("/build/{path...}", build_asset_handler(str(PUBLIC))).name("build.asset")
    router.websocket("/ws/boards/{board}", board_socket).name("ws.board")

    router.middleware(optional).group(lambda g: g.get("/", pages.welcome).name("home"))
    router.middleware(RedirectIfAuthenticated(guard, redirect_to="/boards")).group(
        lambda g: _guest(g)
    )
    router.middleware(Authenticate(guard)).group(_authenticated)


def _guest(g: Router) -> None:
    g.get("/login", auth.login_form).name("login")
    g.post("/login", auth.login).name("login.attempt").middleware(
        Throttle(max_attempts=20, decay_seconds=60.0)
    )
    g.get("/register", auth.register_form).name("register")
    g.post("/register", auth.register).name("register.store")


def _authenticated(g: Router) -> None:
    g.post("/logout", auth.logout).name("logout")
    g.get("/boards", boards.index).name("boards.index")
    g.post("/boards", boards.store).name("boards.store")
    g.get("/boards/{board}", boards.show).name("boards.show")
    g.patch("/boards/{board}", boards.update).name("boards.update")
    g.delete("/boards/{board}", boards.destroy).name("boards.destroy")
    g.get("/boards/{board}/archived", boards.archived).name("boards.archived")
    g.post("/boards/{board}/invites", invites.send).name("invites.send")
    g.get("/invites/{board}/accept", invites.accept).name("invites.accept").middleware(
        ValidateSignature()
    )
    g.prefix("/api").name("api.").middleware(Throttle(max_attempts=300, decay_seconds=60.0)).group(
        _board_api
    )


def _board_api(a: Router) -> None:
    a.get("/boards/{board}/summary", cards.summary).name("summary")
    a.get("/boards/{board}/cards", cards.index).name("cards.index")
    a.post("/boards/{board}/cards", cards.store).name("cards.store")
    a.patch("/boards/{board}/cards/{card}", cards.update).name("cards.update")
    a.post("/boards/{board}/cards/{card}/move", cards.move).name("cards.move")
    a.delete("/boards/{board}/cards/{card}", cards.archive).name("cards.archive")
    a.post("/boards/{board}/cards/{card}/restore", cards.restore).name("cards.restore")
    a.get("/boards/{board}/cards/{card}/comments", comments.list_card_comments).name(
        "comments.card"
    )
    a.post("/boards/{board}/cards/{card}/comments", comments.store_card_comment).name(
        "comments.card.store"
    )
    a.post("/boards/{board}/comments", comments.store_board_comment).name("comments.board.store")
    a.get("/boards/{board}/activity", comments.activity).name("activity.index")


def api(router: Router) -> None:
    """Stateless ``api`` stack: no session, no CSRF."""
    router.get("/node", pages.node).name("node")


__all__ = ["api", "configure_middleware", "web"]
