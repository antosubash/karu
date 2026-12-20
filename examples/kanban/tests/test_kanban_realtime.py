"""WebSocket presence + HTTP→WebSocket broadcast with sender exclusion (real sockets, one node)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import websockets
from websockets.exceptions import InvalidStatus

from kanban.models import Board, Column, User
from kanban.realtime import BoardRealtime
from kanban.testing import PASSWORD, LiveApp, live_app
from karu import model, services_of


async def _prepare(live: LiveApp) -> tuple[Board, Column]:
    pw = await live.app.hasher.make(PASSWORD)
    async with live.app.scope():
        ada = await model.create(User, {"name": "Ada", "email": "ada@example.com", "password": pw})
        bob = await model.create(User, {"name": "Bob", "email": "bob@example.com", "password": pw})
        await model.create(User, {"name": "Eve", "email": "eve@example.com", "password": pw})
        board = await model.create(Board, {"owner_id": ada.id, "name": "B", "slug": "b"})
        await model.attach(board, ada, pivot={"role": "owner"}, relation="members")
        await model.attach(board, bob, pivot={"role": "member"}, relation="members")
        col = await model.create(Column, {"board_id": board.id, "name": "To do", "position": 0})
    return board, col


async def _recv(ws: Any, timeout: float = 5.0) -> dict[str, Any]:
    return json.loads(await asyncio.wait_for(ws.recv(), timeout))


async def _recv_event(ws: Any, event: str) -> dict[str, Any]:
    while True:
        msg = await _recv(ws)
        if msg["event"] == event:
            return msg


async def test_presence_broadcast_exclude_sender_and_auth(tmp_path: Path) -> None:
    async with live_app(tmp_path) as live:
        board, col = await _prepare(live)
        url = f"{live.ws_url}/ws/boards/{board.id}"
        async with (
            httpx.AsyncClient(base_url=live.http_url) as ada_http,
            httpx.AsyncClient(base_url=live.http_url) as bob_http,
            httpx.AsyncClient(base_url=live.http_url) as eve_http,
        ):
            ada_cookie = await live.login(ada_http, "ada@example.com")
            bob_cookie = await live.login(bob_http, "bob@example.com")
            eve_cookie = await live.login(eve_http, "eve@example.com")

            # Anonymous / non-member / cross-origin handshakes are refused before accept.
            for headers in (
                {},
                {"Cookie": eve_cookie},
                {"Cookie": ada_cookie, "Origin": "http://evil.test"},
            ):
                with pytest.raises(InvalidStatus):
                    async with websockets.connect(url, additional_headers=headers):
                        pass

            async with websockets.connect(url, additional_headers={"Cookie": ada_cookie}) as ada_ws:
                hello = await _recv(ada_ws)
                assert hello["event"] == "hello"
                assert [m["info"]["name"] for m in hello["data"]["members"]] == ["Ada"]
                ada_socket = hello["data"]["socket_id"]

                async with websockets.connect(
                    url, additional_headers={"Cookie": bob_cookie}
                ) as bob_ws:
                    bob_hello = await _recv(bob_ws)
                    assert sorted(m["info"]["name"] for m in bob_hello["data"]["members"]) == [
                        "Ada",
                        "Bob",
                    ]
                    joined = await _recv(ada_ws)
                    assert joined["event"] == "presence.joined"
                    assert joined["data"]["info"]["name"] == "Bob"

                    # HTTP handler broadcasts to everyone except the sender's socket.
                    res = await ada_http.post(
                        f"/api/boards/{board.id}/cards",
                        json={"title": "Live card", "column_id": col.id},
                        headers={
                            "X-XSRF-TOKEN": (ada_http.cookies.get("XSRF-TOKEN") or ""),
                            "X-Socket-Id": ada_socket,
                        },
                    )
                    assert res.status_code == 201
                    created = await _recv_event(bob_ws, "card.created")
                    assert created["data"]["card"]["title"] == "Live card"
                    assert created["data"]["actor_id"] is not None
                    await ada_ws.send(json.dumps({"type": "ping"}))
                    assert (await _recv(ada_ws))["event"] == "pong"  # no card.created queued first

                    # Typing indicators are relayed to others only.
                    await bob_ws.send(json.dumps({"type": "typing", "card_id": 1}))
                    typing = await _recv(ada_ws)
                    assert typing["event"] == "card.typing"
                    await bob_ws.send("not json")
                    assert (await _recv(bob_ws))["event"] == "error"

                left = await _recv_event(ada_ws, "presence.left")
                assert left["data"]["info"]["name"] == "Bob"
            await asyncio.sleep(0.1)
            async with live.app.scope():
                hub = services_of(BoardRealtime)
                assert hub.sockets == {} and hub.hub.channels() == []
