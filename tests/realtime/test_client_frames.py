"""What a client may send over a socket, and what happens when it is wrong or too much."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from pydantic import BaseModel

from karu import Options, Routes
from karu.errors import ForbiddenError
from karu.reverb import SUBSCRIPTION_SUCCEEDED, ChannelHub, Connection, serve
from karu.reverb._client_frames import FramePace
from karu.testing import TestClient, WebSocketClosed
from karu.testing.contracts._helpers import FrameRecorder
from karu.validation import validate


class _Typing(BaseModel):
    room: int


def _options(**serving: Any) -> Options:
    return Options(
        routes=Routes(bare=lambda r: r.websocket("/ws", lambda ws: serve(ws, **serving))),
        register=lambda r: r.channel("room.{id}", lambda _ws, id: id == "1"),
    )


async def test_error_in_on_message_is_answered_and_the_socket_stays_open() -> None:
    async def on_message(_conn: Connection, message: dict[str, Any]) -> None:
        if message["event"] == "forbidden":
            raise ForbiddenError("Not your room.")
        if message["event"] == "bug":
            raise KeyError("a secret detail")
        await validate(_Typing, message.get("data"))

    async with (
        TestClient(_options(on_message=on_message)) as client,
        client.websocket("/ws") as ws,
    ):
        await ws.receive_json()
        for event, status, text in (
            ("typing", 422, "The given data was invalid."),
            ("forbidden", 403, "Not your room."),
            ("bug", 500, "Internal Server Error"),
        ):
            await ws.send_json({"event": event, "data": "x"})
            assert await ws.receive_json() == {
                "event": "karu:error",
                "data": {"status": status, "message": text},
            }
        await ws.send_json({"event": "karu:ping"})
        assert (await ws.receive_json())["event"] == "karu:pong"


async def test_flood_is_read_slowly_and_completely() -> None:
    seen: list[int] = []

    def on_message(_conn: Connection, message: dict[str, Any]) -> None:
        seen.append(message["data"])

    options = _options(on_message=on_message, max_frames_per_second=50)
    async with TestClient(options) as client, client.websocket("/ws") as ws:
        await ws.receive_json()
        for n in range(525):
            await ws.send_json({"event": "typing", "data": n})
        await ws.send_json({"event": "karu:ping"})
        started = time.monotonic()
        while (await ws.receive_json())["event"] != "karu:pong":
            pass
        assert time.monotonic() - started > 0.2  # 500 at once, the rest at 50 a second
        assert seen == list(range(525))


async def test_no_frame_is_handled_after_the_socket_was_dropped() -> None:
    seen: list[str] = []

    def on_message(conn: Connection, message: dict[str, Any]) -> None:
        seen.append(message["event"])
        conn.ws.app.reverb.drop(conn, 4001)

    async with (
        TestClient(_options(on_message=on_message)) as client,
        client.websocket("/ws") as ws,
    ):
        await ws.receive_json()
        for event in ("first", "second"):
            await ws.send_json({"event": event})
        with pytest.raises(WebSocketClosed):
            await ws.receive_json()
    assert seen == ["first"]


async def test_frame_pace_must_be_positive() -> None:
    with pytest.raises(ValueError, match="max_frames_per_second"):
        FramePace(0)


async def test_public_channel_with_an_authorizer_asks_it() -> None:
    async with TestClient(_options()) as client, client.websocket("/ws") as ws:
        await ws.receive_json()
        for channel, event in (
            ("room.1", SUBSCRIPTION_SUCCEEDED),
            ("room.2", "karu:subscription_error"),
            ("news", SUBSCRIPTION_SUCCEEDED),
        ):
            await ws.send_json({"event": "karu:subscribe", "data": {"channel": channel}})
            assert (await ws.receive_json())["event"] == event


async def test_frames_for_a_crowd_ask_clients_to_spread_their_requests() -> None:
    hub, first = ChannelHub(), FrameRecorder()
    hub.subscribe("news", first)
    await hub.broadcast("news", "E", {})
    others = [FrameRecorder() for _ in range(700)]
    for index, sock in enumerate(others, start=2):
        hub.subscribe("news", sock)
        if index in (20, 21, 101, 701):
            await hub.broadcast("news", "E", {})
    await asyncio.sleep(0)
    await hub.flush()
    assert [f.get("spread") for f in first.frames] == [None, None, 1000, 2000, 5000]
