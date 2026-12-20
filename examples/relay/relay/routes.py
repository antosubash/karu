"""Route hooks: JSON API (token auth), WebSocket endpoint, signed inbound webhooks."""

from __future__ import annotations

from karu.middleware import ValidateSignature
from karu.rate import Throttle
from karu.routing import Router
from relay.auth import api_guard
from relay.handlers import api, hooks, ws

__all__ = ["api_routes", "bare_routes", "web_routes"]


def api_routes(r: Router) -> None:
    r.post("/users", api.register).name("users.register").middleware(
        Throttle(max_attempts=20, decay_seconds=60.0)
    )

    def authed(g: Router) -> None:
        g.post("/rooms", api.create_room).name("rooms.create")
        g.post("/rooms/{slug}/join", api.join_room).name("rooms.join")
        g.get("/rooms/{slug}/messages", api.list_messages).name("rooms.messages")
        g.post("/rooms/{slug}/messages", api.send_message).name("rooms.send").middleware(
            Throttle(max_attempts=600, decay_seconds=60.0)
        )
        g.get("/rooms/{slug}/presence", api.presence).name("rooms.presence")
        g.post("/rooms/{slug}/webhooks", api.create_webhook).name("rooms.webhooks")
        g.post("/rooms/{slug}/integrations", api.create_integration).name("rooms.integrations")
        g.post("/users/{user}/notify", api.notify_user).name("users.notify")

    r.middleware(api_guard).group(authed)


def web_routes(r: Router) -> None:
    r.websocket("/ws", ws.websocket_handler).name("ws")


def bare_routes(r: Router) -> None:
    r.post("/hooks/{integration}", hooks.inbound_webhook).name("hooks.inbound").middleware(
        ValidateSignature()
    ).where("integration", r"\d+")
