"""Scheduler digest (mail fake), console commands, and node registry."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import timedelta

import pytest
from relay_testkit import AsgiWs, make_app

from karu.testing import TestClient
from relay.bridge import Bridge


@pytest.fixture
async def client() -> AsyncIterator[TestClient]:
    async with TestClient(make_app()) as c, c.refresh_database():
        yield c


async def _user(c: TestClient, name: str, room: str = "lobby") -> str:
    res = await c.command().run("relay:user", name, f"{name}@example.com", f"--room={room}")
    res.assert_success()
    return res.output.split()[1]


async def test_digest_mails_only_offline_users_once(client: TestClient) -> None:
    alice = await _user(client, "alice")
    bob = await _user(client, "bob")
    client.travel(timedelta(minutes=1))
    for body in ("standup in 5", "ship it"):
        res = await client.post_json(
            "/api/rooms/lobby/messages", {"body": body}, headers={"Authorization": f"Bearer {bob}"}
        )
        res.assert_created()
    client.travel(timedelta(minutes=1))

    # alice is connected (present cluster-wide) -> no digest for her
    ws = AsgiWs(client.app, "/ws", f"token={alice}")
    await ws.connect()
    await ws.call({"action": "subscribe", "channel": "presence-room.lobby"})
    with client.fake_mail() as mail:
        (await client.command().run("relay:digest")).assert_success()
        mail.assert_nothing_sent()
    await ws.close()

    with client.fake_mail() as mail:
        out = await client.command().run("relay:digest")
        out.assert_success()
        assert "Sent 0" in out.output  # she was seen on disconnect: nothing new since
    client.travel(timedelta(minutes=1))
    await client.post_json(
        "/api/rooms/lobby/messages",
        {"body": "late news"},
        headers={"Authorization": f"Bearer {bob}"},
    )
    client.travel(timedelta(minutes=1))
    with client.fake_mail() as mail:
        (await client.command().run("relay:digest")).assert_success()
        mail.assert_sent_to("alice@example.com")
        msg = mail.sent_messages()[0]
        assert "late news" in (msg.text or "") and "ship it" not in (msg.text or "")
        assert "1 new message" in msg.subject
    with client.fake_mail() as mail:
        (await client.command().run("relay:digest")).assert_success()
        mail.assert_nothing_sent()  # digest_sent_at advanced


async def test_schedule_registers_digest_on_one_server(client: TestClient) -> None:
    res = await client.command().run("schedule:list")
    res.assert_success()
    assert "relay:digest" in res.output
    task = next(t for t in client.app.schedule.tasks if t.display_name() == "relay:digest")
    assert task.prevents_overlap and task.expr == "*/15 * * * *"


async def test_relay_nodes_command_lists_heartbeating_nodes(client: TestClient) -> None:
    bridge = client.app.services_of(Bridge)
    async with client.scope():
        await bridge.supervise()
    res = await client.command().run("relay:nodes", "--json")
    res.assert_success()
    nodes = json.loads(res.output)
    assert [n["node"] for n in nodes] == ["node-test"]
    table = await client.command().run("relay:nodes")
    assert "Relay nodes (1 live)" in table.output
    client.travel(timedelta(seconds=60))  # heartbeats are judged by the app clock
    assert json.loads((await client.command().run("relay:nodes", "--json")).output) == []


async def test_supervisor_tick_runs_in_lifespan() -> None:
    app = make_app()
    async with TestClient(app):
        await asyncio.sleep(0.3)
        bridge = app.services_of(Bridge)
        assert bridge.listening and bridge.stats["listener_starts"] == 1
