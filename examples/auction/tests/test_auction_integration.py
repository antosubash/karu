"""Integration tier: real uvicorn nodes, real scheduler/worker processes, Redis + Postgres.

Skipped automatically when Redis/Postgres are unreachable. Every spawned process is killed in a
``finally`` (see ``auction_procs``). Run alone with ``pytest -m integration``.
"""

from __future__ import annotations

import asyncio
import json
import random
import time
from typing import Any

import httpx
import pytest
import websockets

from auction_procs import (
    Proc,
    nodes,
    reset_state,
    run_cli,
    services_available,
    sql,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(services_available() is not None, reason=str(services_available())),
]

SELLER_PASSWORD = "correct-horse-1"


async def _register(http: httpx.AsyncClient, base: str, name: str) -> dict[str, Any]:
    res = await http.post(
        f"{base}/api/auth/register",
        json={"name": name, "email": f"{name}@load.test", "password": SELLER_PASSWORD},
    )
    res.raise_for_status()
    data = res.json()
    return {"id": data["user"]["id"], "headers": {"Authorization": f"Bearer {data['token']}"}}


async def _create_auction(http: httpx.AsyncClient, base: str, seller: dict[str, Any]) -> int:
    res = await http.post(
        f"{base}/api/auctions",
        json={"title": "Contended Lot", "starting_price": 1000, "duration_minutes": 120},
        headers=seller["headers"],
    )
    res.raise_for_status()
    return int(res.json()["id"])


async def _storm(urls: list[str], bidders: int = 24, rounds: int = 4) -> tuple[int, list[int]]:
    """Fire ``bidders * rounds`` distinct-amount bids split over every node at once."""
    # <= 40 in flight: redis-py's default pool is 100 connections *per node* and Karu raises
    # MaxConnectionsError instead of waiting (FINDINGS.md), so we stay below that ceiling.
    limits = httpx.Limits(max_connections=40)
    async with httpx.AsyncClient(timeout=120, limits=limits) as http:
        seller = await _register(http, urls[0], "seller")
        users = await asyncio.gather(
            *(_register(http, urls[i % len(urls)], f"bidder{i}") for i in range(bidders))
        )
        aid = await _create_auction(http, urls[0], seller)
        amounts = [1000 + n * 50 for n in range(bidders * rounds)]
        random.Random(7).shuffle(amounts)  # noqa: S311 - test data, not a security value

        async def bid(i: int, r: int) -> int:
            node = urls[(i + r) % len(urls)]
            res = await http.post(
                f"{node}/api/auctions/{aid}/bids",
                json={"amount": amounts[i * rounds + r]},
                headers=users[i]["headers"],
            )
            return res.status_code

        statuses = await asyncio.gather(*(bid(i, r) for i in range(bidders) for r in range(rounds)))
    return aid, list(statuses)


def _violations(aid: int, statuses: list[int]) -> list[str]:
    bids = sql("SELECT id, bidder_id, amount FROM bids WHERE auction_id=%s ORDER BY id", (aid,))
    price, count, top = sql(
        "SELECT current_price, bid_count, highest_bidder_id FROM auctions WHERE id=%s", (aid,)
    )[0]
    problems: list[str] = []
    amounts = [b[2] for b in bids]
    if any(b - a < 100 for a, b in zip([0, *amounts[:-1]], amounts, strict=True) if a):
        problems.append("accepted bids are not strictly increasing by >= min_increment")
    if price != max(amounts, default=0):
        problems.append(f"current_price {price} != max(bid) {max(amounts, default=0)}")
    if count != len(bids):
        problems.append(f"bid_count {count} != rows {len(bids)}")
    if count != statuses.count(201):
        problems.append(f"bid_count {count} != 201 responses {statuses.count(201)}")
    if bids and top != bids[-1][1]:
        problems.append("highest_bidder_id is not the last accepted bidder")
    if set(statuses) - {201, 422}:
        problems.append(f"unexpected statuses {sorted(set(statuses))}")
    return problems


@pytest.mark.parametrize("mode", ["both", "redis", "row"])
async def test_two_nodes_concurrent_bids_stay_consistent(mode: str) -> None:
    """96 bids, 24 bidders, 2 uvicorn processes: no lost update in any *safe* lock mode."""
    reset_state()
    with nodes(2, AUCTION_LOCK_MODE=mode) as urls:
        aid, statuses = await _storm(urls)
    assert _violations(aid, statuses) == []
    assert statuses.count(201) >= 2  # real contention, real winners and losers
    print(f"[{mode}] accepted={statuses.count(201)} rejected={statuses.count(422)}")


async def test_negative_control_without_any_lock_can_corrupt_state() -> None:
    """Mode ``none`` is the unsafe control: if races happen we *see* them (best effort)."""
    seen: list[str] = []
    for _ in range(3):
        reset_state()
        with nodes(2, AUCTION_LOCK_MODE="none") as urls:
            aid, statuses = await _storm(urls, bidders=30, rounds=4)
        seen = _violations(aid, statuses)
        if seen:
            break
    if not seen:
        pytest.skip("race not reproduced in 3 attempts (timing dependent) — control inconclusive")
    print(f"[none] anomalies observed: {seen}")


async def test_two_nodes_per_bidder_rate_limit_is_shared_through_redis() -> None:
    reset_state()
    with nodes(2, AUCTION_BID_RATE_PER_MINUTE="5") as urls:
        async with httpx.AsyncClient(timeout=30) as http:
            seller = await _register(http, urls[0], "seller")
            bidder = await _register(http, urls[0], "greedy")
            aid = await _create_auction(http, urls[0], seller)
            codes = []
            for n in range(8):  # alternate nodes: the budget is global, not per process
                res = await http.post(
                    f"{urls[n % 2]}/api/auctions/{aid}/bids",
                    json={"amount": 1000 + n * 200},
                    headers=bidder["headers"],
                )
                codes.append(res.status_code)
    assert codes[:5] == [201] * 5 and codes[5:] == [429] * 3


def _wait_for_second_in_minute(lo: int = 2, hi: int = 30) -> None:
    """Start both schedulers early in a minute so they cannot straddle a slot boundary."""
    while not lo <= time.gmtime().tm_sec <= hi:
        time.sleep(0.25)


def _seed_expired_auctions(n: int) -> list[int]:
    sql(
        "INSERT INTO users (name,email,password,is_admin,created_at,updated_at) "
        "VALUES ('S','s@sched.test','x',false,now(),now()) ON CONFLICT DO NOTHING"
    )
    uid = sql("SELECT id FROM users WHERE email='s@sched.test'")[0][0]
    ids = []
    for i in range(n):
        row = sql(
            "INSERT INTO auctions (seller_id,title,starting_price,min_increment,current_price,"
            "bid_count,status,ends_at,created_at,updated_at) VALUES "
            "(%s,%s,500,100,500,0,'open',now()-interval '10 minutes',now(),now()) RETURNING id",
            (uid, f"Expired {i}"),
        )
        ids.append(row[0][0])
    return ids


def test_two_schedulers_close_each_auction_exactly_once() -> None:
    reset_state()
    ids = _seed_expired_auctions(8)
    _wait_for_second_in_minute()
    a, b = Proc(["schedule:run"]), Proc(["schedule:run"])
    try:
        out = [a.wait(90), b.wait(90)]
    finally:
        a.stop()
        b.stop()
    winners = [o for o in out if "auction.close-expired" in o and "Ran" in o]
    assert len(winners) == 1, out  # on_one_server: exactly one process executed the task
    rows = sql("SELECT id, status, closed_by FROM auctions WHERE id = ANY(%s)", (ids,))
    assert {r[1] for r in rows} == {"closed"} and len(rows) == 8
    assert len({r[2] for r in rows}) == 1  # one closer process for all of them
    import redis

    client = redis.Redis.from_url("redis://127.0.0.1:6379/1")
    keys = list(client.scan_iter("auction:*schedule:invocations*"))
    assert len(keys) == 1
    assert "1" in str(client.get(keys[0]))
    client.close()


def test_two_close_commands_without_election_still_close_each_auction_once() -> None:
    """Defence in depth: even with no on_one_server guard the row lock keeps closing idempotent."""
    reset_state()
    ids = _seed_expired_auctions(12)
    a, b = Proc(["auction:close-expired"]), Proc(["auction:close-expired"])
    try:
        out = a.wait(90) + b.wait(90)
    finally:
        a.stop()
        b.stop()
    closed_counts = [
        int(line.split("closed ")[1].split(" ")[0])
        for line in out.splitlines()
        if "closed " in line and "auction(s)" in line
    ]
    assert sum(closed_counts) == len(ids), out
    events = sql("SELECT count(*) FROM auctions WHERE id = ANY(%s) AND status='closed'", (ids,))
    assert events[0][0] == len(ids)


async def test_cross_node_realtime_ws_sse_and_relay() -> None:
    """A bid accepted by node A reaches a WebSocket and an SSE client attached to node B."""
    reset_state()
    with nodes(2) as (node_a, node_b):
        async with httpx.AsyncClient(timeout=30) as http:
            seller = await _register(http, node_a, "seller")
            alice = await _register(http, node_a, "alice")
            aid = await _create_auction(http, node_a, seller)
            ws_url = node_b.replace("http", "ws") + "/ws"
            token = alice["headers"]["Authorization"].removeprefix("Bearer ")
            async with (
                websockets.connect(ws_url) as guest,
                websockets.connect(f"{ws_url}?token={token}") as member,
            ):
                await guest.recv()
                await guest.send(json.dumps({"action": "subscribe", "channel": "auctions"}))
                assert json.loads(await guest.recv())["event"] == "subscribed"
                await member.recv()
                await member.send(
                    json.dumps({"action": "subscribe", "channel": f"presence-auction.{aid}"})
                )
                joined = json.loads(await member.recv())
                assert joined["event"] == "subscribed"
                sse_lines: list[str] = []

                async def read_sse() -> None:
                    async with (
                        httpx.AsyncClient(timeout=30) as sse_http,
                        sse_http.stream("GET", f"{node_b}/api/auctions/{aid}/feed") as resp,
                    ):
                        async for line in resp.aiter_lines():
                            sse_lines.append(line)
                            if line.startswith("event: bid"):
                                return

                reader = asyncio.create_task(read_sse())
                await asyncio.sleep(0.5)
                res = await http.post(
                    f"{node_a}/api/auctions/{aid}/bids",
                    json={"amount": 1500},
                    headers=alice["headers"],
                )
                res.raise_for_status()
                frame: dict[str, Any] = {}
                while frame.get("event") != "bid.placed":
                    frame = json.loads(await asyncio.wait_for(guest.recv(), 10))
                assert frame["data"]["amount"] == 1500  # relayed from node A via the DB poll
                await asyncio.wait_for(reader, 10)
                assert any(line.startswith("event: bid") for line in sse_lines)


async def test_queue_worker_delivers_outbid_and_closing_mail() -> None:
    """Outbid (queued listener, ``mail`` queue) and won/sold (SendMailJob) via a real worker."""
    reset_state()
    worker = Proc(["queue:work", "--queue=mail,default"])
    try:
        with nodes(1) as (node,):
            async with httpx.AsyncClient(timeout=30) as http:
                seller = await _register(http, node, "seller")
                alice = await _register(http, node, "alice")
                bob = await _register(http, node, "bob")
                aid = await _create_auction(http, node, seller)
                for who, amount in ((alice, 1000), (bob, 1200)):
                    res = await http.post(
                        f"{node}/api/auctions/{aid}/bids",
                        json={"amount": amount},
                        headers=who["headers"],
                    )
                    res.raise_for_status()
                res = await http.post(f"{node}/api/auctions/{aid}/close", headers=seller["headers"])
                res.raise_for_status()
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                text = worker.output()
                if text.count("mail.sent") >= 3:
                    break
                await asyncio.sleep(0.3)
            text = worker.output()
    finally:
        worker.stop()
    assert text.count("mail.sent") >= 3, text
    assert "alice@load.test" in text and "outbid" in text.lower()
    assert "bob@load.test" in text and "You won" in text


def test_cli_surface_against_postgres() -> None:
    reset_state()
    status = run_cli(["migrate:status"])
    assert (
        status.returncode == 0
        and "m20260101000002_create_auctions" in status.stdout + status.stderr
    )
    listing = run_cli(["schedule:list"])
    assert "auction.close-expired" in listing.stdout + listing.stderr
    seeded = run_cli(["db:seed", "--force"])
    assert seeded.returncode == 0, seeded.stderr
